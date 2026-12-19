from __future__ import annotations

import contextlib
import json
import re
import time
from datetime import datetime, timedelta, tzinfo
from typing import Any
from zoneinfo import ZoneInfo

LOCAL = ZoneInfo("Asia/Shanghai")
Moment = datetime | int | float


def epoch(value: Moment | None = None) -> int:
    if isinstance(value, datetime):
        return int((value if value.tzinfo else value.replace(tzinfo=LOCAL)).timestamp())
    return int(time.time() if value is None else value)


def infer_temporal_bounds(
    category: str, slot_key: str, text: str, *, anchor_now: Moment, timezone: str | tzinfo = LOCAL
) -> dict[str, Any]:
    tz = ZoneInfo(timezone) if isinstance(timezone, str) else timezone
    if isinstance(anchor_now, datetime) and anchor_now.tzinfo is None:
        anchor_now = anchor_now.replace(tzinfo=tz)
    anchor = datetime.fromtimestamp(epoch(anchor_now), tz)
    day = anchor.replace(hour=0, minute=0, second=0, microsecond=0)
    scope = category
    event = expires = None
    if category == "recent" or slot_key in ("当前住处", "临时住处"):
        scope = "recent"
        expires = epoch(anchor + timedelta(days=7))
        match = (
            re.search(r"(?<!\d)(\d{4})[-年/.](\d{1,2})[-月/.](\d{1,2})(?:日|号)?(?!\d)", text)
            or re.search(r"(?<!\d)()(\d{1,2})月(\d{1,2})(?:日|号)?(?!\d)", text)
            or re.search(r"(?<![A-Za-z0-9./-])()(\d{1,2})[-/](\d{1,2})(?:日|号)?(?![A-Za-z0-9./-])", text)
            or re.search(r"(?<![A-Za-z0-9.vV])()(\d{1,2})\.(\d{1,2})(?:日|号)(?!\d)", text)
        )
        target = None
        if match:
            y, m, d = match.groups()
            with contextlib.suppress(ValueError):
                target = day.replace(year=int(y or day.year), month=int(m), day=int(d))
                if not y and target < day and re.search("计划|约定|准备|将于", text):
                    target = target.replace(year=target.year + 1)
        elif re.search("今天|今晚|今早|现在|此刻|明天|后天|刚刚", text):
            target = day + timedelta(days=2 if "后天" in text else int("明天" in text))
        if target:
            scope = (
                "commitment" if target > day or re.search("计划|约定|准备|安排|将于", text) else "transient"
            )
            event = epoch(target)
            expires = epoch(target + timedelta(days=1))
    return dict(temporal_scope=scope, valid_from=epoch(anchor), event_at=event, expires_at=expires)


def legacy_bounds(row):
    # Read-side fallback only. Never write inferred dates into legacy world intervals.
    if row.get("category") != "recent" or row.get("recorded_at") is None:
        return {}
    return infer_temporal_bounds(
        "recent", row.get("slot_key", ""), row.get("text", ""), anchor_now=row["recorded_at"]
    )


def visible_for_prompt(item: Any, now: Moment, *, mode: str = "current") -> bool:
    get = dict(item).get if hasattr(item, "keys") else lambda k, d=None: getattr(item, k, d)
    if get("status") == "forgotten" or get("archived"):
        return False
    if mode == "historical":
        return True
    t = epoch(now)
    if get("status") == "superseded" or get("superseded_by") or get("retracted_at") is not None:
        return False
    if get("valid_from") is not None and t < get("valid_from"):
        return False
    expiry = get("expires_at")
    if expiry is None and get("category") == "recent" and get("recorded_at") is not None:
        expiry = legacy_bounds({k: get(k) for k in ("category", "slot_key", "text", "recorded_at")}).get(
            "expires_at"
        )
    return all(end is None or t < end for end in (expiry, get("valid_until")))


def resolve_current(
    db, world_id: str, *, now: Moment, category: str | None = None, limit: int | None = None
) -> list[dict]:
    rows = db.query(
        "SELECT * FROM claims WHERE world_id=? AND status='confirmed' AND (? IS NULL OR category=?) ORDER BY last_seen DESC,id DESC",
        (world_id, category, category),
    )
    return [dict(r) for r in rows if visible_for_prompt(r, now)][:limit]


def resolve_slot(db, world_id: str, canonical_slot: str, *, now: Moment, context_key: str = "") -> list[dict]:
    from app.memory.hygiene import canonical

    return [
        r
        for r in resolve_current(db, world_id, now=now)
        if (r["canonical_slot"] or canonical(r["slot_key"], r["category"])) == canonical_slot
        and r["context_key"] == context_key
    ]


def resolve_as_of(db, world_id: str, *, valid_at: Moment, known_at: Moment | None = None) -> list[dict]:
    valid = epoch(valid_at)
    known = epoch(known_at)
    results = []
    for kind in ("claim", "fact"):
        rows = {
            str(r["id"]): dict(r) for r in db.query(f"SELECT * FROM {kind}s WHERE world_id=?", (world_id,))
        }
        versions = {}
        for r in db.query(
            "SELECT * FROM memory_revisions WHERE world_id=? AND kind=? AND recorded_at<=? ORDER BY id",
            (world_id, kind, known),
        ):
            if r["retracted_at"] is None or known < r["retracted_at"]:
                versions[r["item_id"]] = json.loads(r["snapshot_json"])
        for key, current in rows.items():
            if current.get("status") == "forgotten":
                continue
            row = versions.get(key, current)
            if (
                (row.get("recorded_at") or 0) > known
                or row.get("archived")
                or row.get("status", "confirmed") != "confirmed"
            ):
                continue
            if row.get("retracted_at") is not None and known >= row["retracted_at"]:
                continue
            if (row.get("valid_from") is None or valid >= row["valid_from"]) and (
                row.get("valid_until") is None or valid < row["valid_until"]
            ):
                results.append(dict(row, kind=kind))
    return results


def revise(db, kind, key, changes, *, now=None, reason="", batch="", new=False, source=None):
    # Caller holds db.write(). Close system time independently of world validity.
    stamp = epoch(now)
    table = kind + "s"

    def read():
        row = dict(db.query_one(f"SELECT * FROM {table} WHERE id=?", (key,)))
        row.pop("embedding", None)
        return row

    old = read()
    ref = (old["world_id"], kind, str(key))

    def save(row, end=None):
        db.execute(
            "INSERT INTO memory_revisions(world_id,kind,item_id,revision,recorded_at,retracted_at,valid_from,valid_until,snapshot_json,batch_id,reason) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (
                *ref,
                row["revision"],
                row["recorded_at"] if row["recorded_at"] is not None else stamp,
                end,
                row["valid_from"],
                row["valid_until"],
                json.dumps(row, ensure_ascii=False),
                batch,
                reason,
            ),
        )

    if not new:
        count = db.execute(
            "UPDATE memory_revisions SET retracted_at=? WHERE world_id=? AND kind=? AND item_id=? AND revision=? AND retracted_at IS NULL",
            (stamp, *ref, old["revision"]),
        ).rowcount
        if not count:
            save(old, stamp)
    fields = dict(changes, revision=old["revision"] + int(not new), recorded_at=stamp)
    db.execute(
        f"UPDATE {table} SET " + ",".join(f"{k}=?" for k in fields) + " WHERE id=?", (*fields.values(), key)
    )
    row = read()
    save(row)
    if source is not None:
        db.execute(
            "INSERT INTO memory_sources(world_id,kind,item_id,revision,message_id,episode_id,quote,source_hash,source_type) VALUES(?,?,?,?,?,?,?,?,?)",
            (
                *ref,
                row["revision"],
                source.get("message_id"),
                source.get("episode_id"),
                source.get("quote", ""),
                source.get("hash", ""),
                source.get("type", "user_message"),
            ),
        )
    from app.memory.graph import index_item

    index_item(db, ref[0], kind, key)
    return row
