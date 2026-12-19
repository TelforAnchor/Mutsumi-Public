"""记忆包的读取/注入/使用指标与高频锁定。

设计目标：
- `retrieved_count`：被检索器选中；
- `injected_count`：真的进入 prompt；
- `used_count`：预留的“实际被使用”计数，当前由后台/后续检测维护；
- 高频包自动锁定，退出 GC 候选，避免常见记忆被压掉。

所有列都是附加列；旧库在启动时幂等补列，旧代码仍可读取旧字段。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

USAGE_COLUMNS: dict[str, str] = {
    "retrieved_count": "INTEGER NOT NULL DEFAULT 0",
    "injected_count": "INTEGER NOT NULL DEFAULT 0",
    "used_count": "INTEGER NOT NULL DEFAULT 0",
    "last_retrieved_at": "TEXT",
    "last_injected_at": "TEXT",
    "last_used_at": "TEXT",
    "lock_reason": "TEXT NOT NULL DEFAULT ''",
    "locked_at": "TEXT",
}

DEFAULT_LOCK_RETRIEVED = 30
DEFAULT_LOCK_INJECTED = 10
DEFAULT_LOCK_USED = 3


def _columns(db: Any, table: str = "episodes") -> set[str]:
    return {str(row["name"]) for row in db.query(f"PRAGMA table_info({table})")}


def ensure_usage_columns(db: Any) -> list[str]:
    """幂等补列；返回本次新增列。"""
    present = _columns(db)
    todo = [name for name in USAGE_COLUMNS if name not in present]
    if not todo:
        return []
    with db.write() as conn:
        for name in todo:
            conn.execute(f"ALTER TABLE episodes ADD COLUMN {name} {USAGE_COLUMNS[name]}")
    return todo


def _threshold(settings: Any, name: str, default: int) -> int:
    try:
        value = int(getattr(settings, name, default))
    except (TypeError, ValueError):
        value = default
    return max(1, value)


def auto_lock_high_use(store: Any, settings: Any) -> int:
    """把检索/注入/使用次数高的包自动固定，返回本次锁定数。

    只看当前世界、未归档、原始层（compression_level=0）。
    已固定/已归档包不重复处理。
    """
    retrieved = _threshold(settings, "gc_lock_retrieved_threshold", DEFAULT_LOCK_RETRIEVED)
    injected = _threshold(settings, "gc_lock_injected_threshold", DEFAULT_LOCK_INJECTED)
    used = _threshold(settings, "gc_lock_used_threshold", DEFAULT_LOCK_USED)
    now = datetime.now().isoformat(timespec="seconds")
    rows = store.db.query(
        "SELECT id FROM episodes WHERE world_id = ? AND archived = 0"
        " AND compression_level = 0 AND pinned = 0"
        " AND (retrieved_count >= ? OR hit_count >= ? OR injected_count >= ? OR used_count >= ?)"
        " ORDER BY (injected_count * 2 + retrieved_count + used_count * 3) DESC",
        (store.world_id, retrieved, retrieved, injected, used),
    )
    if not rows:
        return 0
    ids = [int(row["id"]) for row in rows]
    with store.db.write() as conn:
        for episode_id in ids:
            conn.execute(
                "UPDATE episodes SET pinned = 1, lock_reason = ?, locked_at = ?"
                " WHERE id = ? AND world_id = ?",
                ("高频读取/注入" if len(ids) else "高频使用", now, episode_id, store.world_id),
            )
    store.db.bump_revision()
    return len(ids)
