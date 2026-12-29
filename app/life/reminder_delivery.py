"""Keep uncertain deliveries out of the send queue without treating them as confirmed."""
from __future__ import annotations

import json
from datetime import datetime

from app.memory.db import Database

# All queue readers alias reminders as r. Older versions stored only an ISO timestamp here.
PENDING = """r.sent=0 AND r.cancelled_at='' AND NOT EXISTS (
    SELECT 1 FROM meta WHERE key='reminder:unknown:' || r.id AND value<>'')"""


def record_uncertain(db: Database, reminder_id: int, now: datetime, status: str, delivered: list[str]) -> None:
    # One row identifies one occurrence, even when the series continues on another day.
    detail = dict(attempted=now.isoformat(), status=status, delivered=delivered)
    db.set_meta(f"reminder:unknown:{reminder_id}", json.dumps(detail, ensure_ascii=False))


def _detail(raw: str) -> dict:
    if raw.startswith("{"):
        return json.loads(raw)
    return {"attempted": raw, "status": "unknown", "delivered": []}


def attempted_at(db: Database, reminder_id: int) -> datetime | None:
    raw = db.get_meta(f"reminder:unknown:{reminder_id}")
    return datetime.fromisoformat(_detail(raw)["attempted"]) if raw else None


def checks(db: Database, world: str, conversation: str) -> list[dict]:
    rows = db.query(
        "SELECT r.id,r.text,r.at,m.value FROM reminders r JOIN meta m ON m.key='reminder:unknown:' || r.id"
        " WHERE r.world_id=? AND r.conversation_id=? AND m.value<>'' ORDER BY r.at DESC,r.id DESC",
        (world, conversation),
    )
    result = []
    for row in rows:
        info = _detail(row["value"])
        if not info.get("checked"):
            result.append({"id": row["id"], "text": row["text"], "at": row["at"], **info})
    return result


def acknowledge(db: Database, world: str, conversation: str, reminder_id: int, now: datetime) -> bool:
    """Acknowledge the notice only. Keep the original outcome and never requeue."""
    with db.write():
        raw = db.scalar(
            "SELECT m.value FROM reminders r JOIN meta m ON m.key='reminder:unknown:' || r.id"
            " WHERE r.id=? AND r.world_id=? AND r.conversation_id=?",
            (reminder_id, world, conversation),
        )
        if not raw:
            return False
        detail = _detail(raw)
        if not detail.get("checked"):
            detail["checked"] = now.isoformat()
            db.set_meta(f"reminder:unknown:{reminder_id}", json.dumps(detail, ensure_ascii=False))
        return True
