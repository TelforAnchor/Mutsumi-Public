"""意愿与底线：三档分级 + 突破后的降级与正反馈。

档位（用户定稿）：

- `soft`：不想做，但**强烈要求**（同一请求第二次）或**她特别高兴**（mood ≥ 60）时可以突破；
  突破后情绪加分、抗性 −1（最低 1），并记一条 `#突破` 的事件。
- `conditional`：只有命中 `condition`（逗号分隔的关键词）才答应。
- `absolute`：绝对不做，只能由用户在后台改档。

判定全在程序里完成（0 token）；模型只负责"把拒绝说得像她"。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from app.core.logging import get_logger
from app.memory.db import Database

log = get_logger("life.boundaries")

SOFT = "soft"
CONDITIONAL = "conditional"
ABSOLUTE = "absolute"
TIERS = (SOFT, CONDITIONAL, ABSOLUTE)

BREAKTHROUGH_MOOD_BONUS = 10.0
BREAKTHROUGH_MOOD_THRESHOLD = 60.0
INSISTENCE_THRESHOLD = 2

DEFAULT_BOUNDARIES: tuple[dict[str, Any], ...] = (
    {
        "tier": ABSOLUTE,
        "topic": "恐怖片/恐怖电影/恐怖片",
        "condition": "",
        "resistance": 5,
    },
    {
        "tier": CONDITIONAL,
        "topic": "熬夜/通宵",
        "condition": "提前约定,她主动,答应过",
        "resistance": 4,
    },
    {
        "tier": CONDITIONAL,
        "topic": "逃课/翘课",
        "condition": "身体不舒服,有正事",
        "resistance": 4,
    },
    {
        "tier": ABSOLUTE,
        "topic": "半夜出门/半夜出去/深夜出门",
        "condition": "",
        "resistance": 5,
    },
    {
        "tier": SOFT,
        "topic": "吃黄瓜/吃她种的黄瓜",
        "condition": "",
        "resistance": 2,
    },
    {
        "tier": SOFT,
        "topic": "看电影/陪我电影",
        "condition": "",
        "resistance": 3,
    },
)


@dataclass
class Boundary:
    id: int
    tier: str
    topic: str
    condition: str
    resistance: int
    breakthroughs: int
    last_broken_at: str | None
    enabled: bool

    def matches(self, text: str) -> bool:
        """话题里任一片段命中即可；整段没中时退到 2-gram
        （「吃黄瓜」也要能匹配「吃一根黄瓜嘛」）。"""
        for piece in (part.strip() for part in self.topic.split("/")):
            if not piece:
                continue
            if piece in text:
                return True
            if len(piece) >= 2 and any(
                piece[index : index + 2] in text for index in range(len(piece) - 1)
            ):
                return True
        return False

    def condition_met(self, text: str) -> bool:
        keywords = [piece.strip() for piece in self.condition.split(",") if piece.strip()]
        return not keywords or any(keyword in text for keyword in keywords)


@dataclass
class BoundaryVerdict:
    allowed: bool
    tier: str
    topic: str
    reason: str = ""
    breakthrough: bool = False
    mood_bonus: float = 0.0
    boundary_id: int = 0


META_SEEDED = "boundaries_seeded"


def ensure_defaults(db: Database, *, now: datetime | None = None) -> int:
    """只在**第一次**初始化时补默认底线。

    早先每次打开页面都逐条补，用户删掉的内置底线会在下一次 GET 时被重新种回来：
    界面提示“删除成功”，刷新后它还在。种一次、记标记，删除才会是永久的。
    """
    if db.get_meta(META_SEEDED) == "1":
        return 0
    created = _insert_missing(db, now=now)
    db.set_meta(META_SEEDED, "1")
    return created


def restore_defaults(db: Database, *, now: datetime | None = None) -> int:
    """后台「恢复默认」：把缺的内置底线补回来（不覆盖已改过的）。"""
    created = _insert_missing(db, now=now)
    db.set_meta(META_SEEDED, "1")
    return created


def _insert_missing(db: Database, *, now: datetime | None = None) -> int:
    moment = (now or datetime.now()).isoformat(timespec="seconds")
    created = 0
    with db.write() as conn:
        for item in DEFAULT_BOUNDARIES:
            exists = conn.execute(
                "SELECT 1 FROM boundaries WHERE tier = ? AND topic = ?",
                (item["tier"], item["topic"]),
            ).fetchone()
            if exists:
                continue
            conn.execute(
                "INSERT INTO boundaries(tier, topic, condition, resistance, updated_at)"
                " VALUES(?,?,?,?,?)",
                (item["tier"], item["topic"], item["condition"], item["resistance"], moment),
            )
            created += 1
    return created


def list_boundaries(db: Database, *, tier: str | None = None) -> list[Boundary]:
    clause = " WHERE enabled = 1"
    params: list[Any] = []
    if tier in TIERS:
        clause += " AND tier = ?"
        params.append(tier)
    rows = db.query(
        "SELECT * FROM boundaries" + clause + " ORDER BY CASE tier"
        " WHEN 'absolute' THEN 0 WHEN 'conditional' THEN 1 ELSE 2 END, id",
        tuple(params),
    )
    return [
        Boundary(
            id=int(row["id"]),
            tier=str(row["tier"]),
            topic=str(row["topic"]),
            condition=str(row["condition"]),
            resistance=int(row["resistance"]),
            breakthroughs=int(row["breakthroughs"]),
            last_broken_at=row["last_broken_at"],
            enabled=bool(row["enabled"]),
        )
        for row in rows
    ]


def upsert_boundary(db: Database, *, tier: str, topic: str, **fields: Any) -> int:
    """后台编辑用：按 (tier, topic) 新增或更新。"""
    if tier not in TIERS:
        raise ValueError(f"未知档位: {tier}")
    cleaned = str(topic or "").strip()
    if not cleaned:
        raise ValueError("底线内容不能为空")
    moment = datetime.now().isoformat(timespec="seconds")
    existing = db.query_one(
        "SELECT id FROM boundaries WHERE tier = ? AND topic = ?", (tier, cleaned)
    )
    if existing is None:
        cursor = db.execute(
            "INSERT INTO boundaries(tier, topic, condition, resistance, enabled, updated_at)"
            " VALUES(?,?,?,?,?,?)",
            (
                tier,
                cleaned,
                str(fields.get("condition") or ""),
                max(1, min(5, int(fields.get("resistance") or 3))),
                1 if fields.get("enabled", True) else 0,
                moment,
            ),
        )
        return int(cursor.lastrowid or 0)
    db.execute(
        "UPDATE boundaries SET condition = ?, resistance = ?, enabled = ?, updated_at = ?"
        " WHERE id = ?",
        (
            str(fields.get("condition") or ""),
            max(1, min(5, int(fields.get("resistance") or 3))),
            1 if fields.get("enabled", True) else 0,
            moment,
            int(existing["id"]),
        ),
    )
    return int(existing["id"])


def evaluate_request(
    db: Database,
    text: str,
    *,
    insistence: int = 1,
    mood: float = 0.0,
    now: datetime | None = None,
) -> BoundaryVerdict | None:
    """看这句话有没有踩到底线；没有命中返回 None。

    `insistence` 是同一请求在本轮/短窗口内出现的次数（第二次算"强烈要求"）。
    """
    for boundary in list_boundaries(db):
        if not boundary.matches(text):
            continue
        if boundary.tier == ABSOLUTE:
            return BoundaryVerdict(
                allowed=False,
                tier=boundary.tier,
                topic=boundary.topic,
                reason="这是她绝对不做的事",
                boundary_id=boundary.id,
            )
        if boundary.tier == CONDITIONAL:
            if boundary.condition_met(text):
                return BoundaryVerdict(
                    allowed=True,
                    tier=boundary.tier,
                    topic=boundary.topic,
                    reason="命中了她能接受的条件",
                    boundary_id=boundary.id,
                )
            return BoundaryVerdict(
                allowed=False,
                tier=boundary.tier,
                topic=boundary.topic,
                reason="除非特定情况，否则她不会答应",
                boundary_id=boundary.id,
            )

        # soft
        can_break = insistence >= INSISTENCE_THRESHOLD or mood >= BREAKTHROUGH_MOOD_THRESHOLD
        if not can_break:
            return BoundaryVerdict(
                allowed=False,
                tier=boundary.tier,
                topic=boundary.topic,
                reason="她不太愿意；除非你真的很坚持，或者她今天心情特别好",
                boundary_id=boundary.id,
            )
        record_breakthrough(db, boundary.id, now=now)
        return BoundaryVerdict(
            allowed=True,
            tier=boundary.tier,
            topic=boundary.topic,
            reason="她勉强答应了，但嘴上不会太情愿",
            breakthrough=True,
            mood_bonus=BREAKTHROUGH_MOOD_BONUS,
            boundary_id=boundary.id,
        )
    return None


def record_breakthrough(db: Database, boundary_id: int, *, now: datetime | None = None) -> None:
    """突破一次：抗性 −1（最低 1），计数 +1。"""
    moment = (now or datetime.now()).isoformat(timespec="seconds")
    db.execute(
        "UPDATE boundaries SET resistance = MAX(1, resistance - 1),"
        " breakthroughs = breakthroughs + 1, last_broken_at = ? WHERE id = ?",
        (moment, boundary_id),
    )


def update_boundary(db: Database, boundary_id: int, **fields: Any) -> bool:
    updates: dict[str, Any] = {}
    if "topic" in fields and str(fields["topic"]).strip():
        updates["topic"] = str(fields["topic"]).strip()[:120]
    if "condition" in fields:
        updates["condition"] = str(fields["condition"] or "")[:200]
    if "resistance" in fields:
        updates["resistance"] = max(1, min(5, int(fields["resistance"])))
    if "enabled" in fields:
        updates["enabled"] = 1 if fields["enabled"] else 0
    if not updates:
        return False
    updates["updated_at"] = datetime.now().isoformat(timespec="seconds")
    assignments = ", ".join(f"{key} = ?" for key in updates)
    cursor = db.execute(
        f"UPDATE boundaries SET {assignments} WHERE id = ?",
        [*updates.values(), boundary_id],
    )
    return bool(cursor.rowcount)


def delete_boundary(db: Database, boundary_id: int) -> bool:
    cursor = db.execute("DELETE FROM boundaries WHERE id = ?", (boundary_id,))
    return bool(cursor.rowcount)
