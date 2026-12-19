"""分区生命周期的共享清单与新部件迁移，避免每加功能都漏搬一张表。"""
from __future__ import annotations

import json
import re
import uuid
from datetime import datetime
from typing import Any

from app.memory.adaptation import AdaptationStore


def scoped_tables(db: Any) -> list[str]:
    tables = [str(r["name"]) for r in db.query("SELECT name FROM sqlite_master WHERE type='table'")]
    return [t for t in tables if re.fullmatch(r"[a-z_]+", t) and t not in {"worlds", "contacts"}
            and any(r["name"] == "world_id" for r in db.query(f"PRAGMA table_info({t})"))]


def metadata_keys(db: Any, world: str) -> list[str]:
    pattern = re.compile(r"(?:^|:)" + re.escape(world) + r"(?=:|$)")
    return [str(r["key"]) for r in db.query("SELECT key FROM meta") if pattern.search(str(r["key"]))]


def purge_extras(db: Any, world: str, handled: set[str]) -> dict[str, int]:
    # coverage 引用批次，必须先删引用，不能让部分删除停在外键错误上。
    db.execute("DELETE FROM archive_coverage WHERE batch_id IN"
               " (SELECT batch_id FROM consolidation_batches WHERE world_id=?)", (world,))
    counts = {}
    for table in scoped_tables(db):
        if table not in handled:
            counts[table] = db.execute(f"DELETE FROM {table} WHERE world_id=?", (world,)).rowcount
    for key in metadata_keys(db, world):
        db.execute("DELETE FROM meta WHERE key=?", (key,))
    for row in db.query("SELECT key,value FROM meta WHERE key LIKE 'world_merge_history:%'"):
        try:
            payload = json.loads(row["value"])
            if world in {payload.get("source"), payload.get("target")}:
                db.execute("DELETE FROM meta WHERE key=?", (row["key"],))
        except (TypeError, ValueError):
            continue
    return counts


def merge_extras(db: Any, source: str, target: str, handled: set[str]) -> dict[str, int]:
    counts = {}
    preserved: dict[str, Any] = {"source": source, "target": target, "conflicts": {}, "metadata": {}}
    state = db.query_one("SELECT * FROM state WHERE world_id=?", (source,))
    if state is not None:
        preserved["conflicts"]["state"] = [dict(state)]
    for table in scoped_tables(db):
        if table in handled:
            continue
        counts[table] = db.execute(f"UPDATE OR IGNORE {table} SET world_id=? WHERE world_id=?",
                                   (target, source)).rowcount
        conflicts = db.query(f"SELECT * FROM {table} WHERE world_id=?", (source,))
        if conflicts:
            # 例如同一天的日程、同会话活动：目标优先，源内容留审计快照而不丢弃。
            preserved["conflicts"][table] = [dict(row) for row in conflicts]
            db.execute(f"DELETE FROM {table} WHERE world_id=?", (source,))
    source_key = f"adaptation:{source}"
    if db.get_meta(source_key):
        src = AdaptationStore(db, source).snapshot()
        dst = AdaptationStore(db, target).snapshot()
        preserved["metadata"][source_key] = json.loads(json.dumps(src, ensure_ascii=False))
        existing_ids = {item["id"] for item in dst["items"]}
        for item in src["items"]:
            if item["id"] in existing_ids:
                continue
            dst["items"].append(item)
        dst["version"] += 1
        dst["history"].append({"version": dst["version"], "action": "merge", "item_id": "",
                               "source_world": source, "at": datetime.now().astimezone().isoformat(timespec="seconds")})
        dst["world_id"] = target
        dst["last_review_hash"] = ""
        db.set_meta(f"adaptation:{target}", json.dumps(dst, ensure_ascii=False))
    pattern = re.compile(r"(^|:)" + re.escape(source) + r"(?=:|$)")
    for key in metadata_keys(db, source):
        raw = db.get_meta(key)
        preserved["metadata"].setdefault(key, raw)
        new_key = pattern.sub(lambda match: match[1] + target, key)
        if new_key != key and not db.get_meta(new_key):
            db.set_meta(new_key, raw)
        db.execute("DELETE FROM meta WHERE key=?", (key,))
    if preserved["conflicts"] or preserved["metadata"]:
        db.set_meta(f"world_merge_history:{uuid.uuid4().hex}", json.dumps(preserved, ensure_ascii=False, default=str))
    return counts
