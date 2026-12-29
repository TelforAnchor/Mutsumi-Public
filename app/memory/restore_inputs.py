"""Merge unprocessed receipts into a validated, offline snapshot before publication."""
from __future__ import annotations

import json
from contextlib import closing
from pathlib import Path

from app.memory.db import Database
from app.qq.models import IncomingMessage

_TERMINAL = {"complete", "ignored", "silent"}


def _receipt(db: Database, key: str):
    return db.query_one("SELECT * FROM inbox WHERE receipt_id=?", (key,))


def _copy_receipt(target, row, state):
    target.execute(
        "INSERT INTO inbox(receipt_id,world_id,conversation_id,raw_text,metadata_json,received_at,state)"
        " VALUES(?,?,?,?,?,?,?) ON CONFLICT(receipt_id) DO UPDATE SET state=excluded.state",
        (row["receipt_id"], row["world_id"], row["conversation_id"], row["raw_text"],
         row["metadata_json"], row["received_at"], state),
    )


def _merge_sleeping(source: Database, target: Database) -> set[str]:
    """A merged wake-up turn must be retained or retired as a whole."""
    queued = set()
    groups = {}
    # An older snapshot may still contain a turn answered before the restore.
    for db in (target, source):
        for item in db.query("SELECT * FROM sleeping_inputs ORDER BY id"):
            key, world = item["receipt_id"], item["world_id"]
            body = json.loads(item["payload"])
            ids = body["receipt_ids"]
            if not isinstance(ids, list) or not ids or ids[0] != key or len(set(ids)) != len(ids):
                raise ValueError("夜间留言的接收编号不完整")
            conversation = IncomingMessage(**body).conversation_id
            originals = [_receipt(db, uid) for uid in ids]
            if any(not r or r["world_id"] != world for r in originals):
                raise ValueError("夜间留言缺少同一分区的接收记录")
            if any(row["conversation_id"] != conversation for row in originals):
                raise ValueError("夜间留言与接收记录的会话不一致")
            if any(groups.setdefault(uid, key) != key for uid in ids):
                raise ValueError("夜间留言合并范围重叠")
            other = source if db is target else target
            states = []
            for uid, row in zip(ids, originals, strict=True):
                peer = _receipt(other, uid)
                if peer and (peer["world_id"], peer["conversation_id"]) != (world, row["conversation_id"]):
                    raise ValueError("夜间留言的分区或会话冲突")
                states.append(next((r["state"] for r in (row, peer) if r and r["state"] in _TERMINAL), None))
            if any(states):
                if not all(states):
                    raise ValueError("合并的夜间留言仅部分处理，请先核对")
                target.execute("DELETE FROM sleeping_inputs WHERE receipt_id=?", (key,))
                for uid, state in zip(ids, states, strict=True):
                    target.execute("UPDATE inbox SET state=? WHERE receipt_id=? AND state='sleeping'", (state, uid))
                continue
            if db is target:
                continue
            if queued.intersection(ids):
                raise ValueError("夜间留言接收编号重复")
            queued.update(ids)
            previous = target.query_one("SELECT payload FROM sleeping_inputs WHERE receipt_id=?", (key,))
            if previous and json.loads(previous["payload"])["receipt_ids"] != ids:
                raise ValueError("夜间留言合并范围发生变化")
            for row in originals:
                _copy_receipt(target, row, "sleeping")
            # Message IDs are local to a database. Reuse only the target's receipt mapping.
            body["stored_user_id"] = None
            target.execute(
                "INSERT INTO sleeping_inputs(receipt_id,world_id,payload) VALUES(?,?,?)"
                " ON CONFLICT(receipt_id) DO UPDATE SET payload=excluded.payload",
                (key, world, json.dumps(body, ensure_ascii=False)),
            )
    return queued


def preserve_inputs(source: Database, staged: Path) -> None:
    with closing(Database(staged)) as target:
        # Only the main file is published. Do not rely on a best-effort checkpoint in close().
        if target.scalar("PRAGMA journal_mode=DELETE") != "delete":
            raise RuntimeError("暂存库未能合并写入日志，已停止恢复")
        _merge_inputs(source, target)


def _merge_inputs(source: Database, target: Database) -> None:
    with target.write():
        # Some snapshots predate a completed reply. Do not replay those pending inputs.
        for row in target.query("SELECT receipt_id,world_id,conversation_id FROM inbox "
                                "WHERE state IN ('pending','processing','interrupted','failed')"):
            live = _receipt(source, row["receipt_id"])
            if live and live["state"] in _TERMINAL:
                if (live["world_id"], live["conversation_id"]) != (row["world_id"], row["conversation_id"]):
                    raise ValueError("已处理消息的分区或会话冲突")
                target.execute("UPDATE inbox SET state=? WHERE receipt_id=?", (live["state"], row["receipt_id"]))
        queued = _merge_sleeping(source, target)
        for row in source.query(
            "SELECT * FROM inbox WHERE state IN ('pending','processing','interrupted','failed','sleeping') ORDER BY rowid"
        ):
            key = row["receipt_id"]
            if key in queued:
                continue
            old = _receipt(target, key)
            if old and (old["world_id"], old["conversation_id"]) != (row["world_id"], row["conversation_id"]):
                raise ValueError("待处理消息的分区或会话冲突")
            if old and old["state"] in _TERMINAL | {"sleeping"}:
                continue
            if row["state"] == "sleeping":
                raise ValueError("待回复的夜间留言缺少原始队列")
            _copy_receipt(target, row, "interrupted")
