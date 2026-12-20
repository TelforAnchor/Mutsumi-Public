"""记忆回访：每隔几天，从旧记忆里挑一条自然地想起来。

规则（方案 §11.4）：

- 每周最多 2–3 次；
- 只挑 21 天以上、重要度 ≥0.6、被提起 ≤2 次、未归档的原始包；
- 同一条 60 天内不重复；
- 优先挑「当时没说完」的包；
- **不额外调用模型**：只是往 prompt 里加一句提示，由她决定要不要说。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timedelta

from app.core.logging import get_logger
from app.memory.db import Database

log = get_logger("memory.resurface")

MIN_AGE_DAYS = 21
REPEAT_DAYS = 60
MIN_IMPORTANCE = 0.6
MAX_HIT_COUNT = 2


@dataclass
class ResurfacePick:
    id: int
    title: str
    day: str
    summary: str
    thoughts: str
    unresolved: list[str]
    importance: float

    def prompt_line(self) -> str:
        from app.memory.experience import feeling_line

        line = f"（{self.day}）{self.title}：{self.summary[:80]}"
        line += feeling_line(self.thoughts, "", important=self.importance >= .70)
        if self.unresolved:
            line += f"；当时还没说完：{self.unresolved[0][:40]}"
        return line


def _count_since(db: Database, world_id: str, since: datetime) -> int:
    return int(
        db.scalar(
            "SELECT COUNT(*) FROM resurface_log WHERE world_id = ? AND at >= ?",
            (world_id, since.isoformat(timespec="seconds")),
            default=0,
        )
        or 0
    )


def _recent_ids(db: Database, world_id: str, since: datetime) -> set[int]:
    rows = db.query(
        "SELECT packet_id FROM resurface_log WHERE world_id = ? AND at >= ?",
        (world_id, since.isoformat(timespec="seconds")),
    )
    return {int(row["packet_id"]) for row in rows}


def pick_resurface(
    db: Database,
    world_id: str,
    *,
    now: datetime | None = None,
    weekly_max: int = 3,
    min_importance: float = MIN_IMPORTANCE,
) -> ResurfacePick | None:
    """挑一条可以自然想起的旧记忆；本周配额用完就返回 None。"""
    moment = now or datetime.now()
    if _count_since(db, world_id, moment - timedelta(days=7)) >= max(0, weekly_max):
        return None

    recently = _recent_ids(db, world_id, moment - timedelta(days=REPEAT_DAYS))
    cutoff = (moment - timedelta(days=MIN_AGE_DAYS)).isoformat(timespec="seconds")
    rows = db.query(
        "SELECT id, title, day, summary, thoughts, unresolved_json, importance"
        " FROM episodes WHERE world_id = ? AND archived = 0 AND compression_level = 0"
        " AND importance >= ? AND hit_count <= ? AND created_at <= ?"
        " ORDER BY importance DESC, created_at ASC LIMIT 40",
        (world_id, min_importance, MAX_HIT_COUNT, cutoff),
    )
    for row in rows:
        packet_id = int(row["id"])
        if packet_id in recently:
            continue
        try:
            unresolved = json.loads(row["unresolved_json"] or "[]")
        except (TypeError, ValueError):
            unresolved = []
        return ResurfacePick(
            id=packet_id,
            title=str(row["title"]),
            day=str(row["day"]),
            summary=str(row["summary"]),
            thoughts=str(row["thoughts"]),
            unresolved=[str(item) for item in unresolved][:2] if isinstance(unresolved, list) else [],
            importance=float(row["importance"]),
        )
    return None


def note_resurface(
    db: Database, world_id: str, packet_id: int, *, now: datetime | None = None
) -> None:
    moment = now or datetime.now()
    db.execute(
        "INSERT INTO resurface_log(world_id, packet_id, at) VALUES(?,?,?)",
        (world_id, packet_id, moment.isoformat(timespec="seconds")),
    )


def recent_resurfaces(db: Database, world_id: str, *, limit: int = 20) -> list[dict]:
    rows = db.query(
        "SELECT r.id, r.packet_id, r.at, e.title FROM resurface_log r"
        " LEFT JOIN episodes e ON e.id = r.packet_id"
        " WHERE r.world_id = ? ORDER BY r.id DESC LIMIT ?",
        (world_id, limit),
    )
    return [dict(row) for row in rows]
