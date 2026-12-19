"""记忆回访：年龄/重要度门槛、每周配额、60 天去重、prompt 提示。"""

from __future__ import annotations

from datetime import datetime, timedelta
from types import SimpleNamespace

from app.memory.db import Database
from app.memory.resurface import (
    note_resurface,
    pick_resurface,
    recent_resurfaces,
)
from app.memory.store import MemoryStore


def _add_old(
    store: MemoryStore,
    title: str,
    *,
    days: int,
    importance: float = 0.7,
    unresolved: list[str] | None = None,
    hit_count: int = 0,
) -> int:
    episode_id = store.add_episode(
        day="2026-08-01",
        time_of_day="晚上",
        title=title,
        summary=f"{title} 的摘要",
        importance=importance,
        thoughts="当时没说的话",
        unresolved=unresolved or [],
        tags=["旧事"],
    )
    stamp = (datetime.now() - timedelta(days=days)).isoformat(timespec="seconds")
    store.db.execute(
        "UPDATE episodes SET created_at = ?, hit_count = ? WHERE id = ?",
        (stamp, hit_count, episode_id),
    )
    return episode_id


class TestSelection:
    def test_picks_an_old_important_packet(self, store: MemoryStore) -> None:
        old = _add_old(store, "两个月前的约定", days=60)

        pick = pick_resurface(store.db, store.world_id)

        assert pick is not None
        assert pick.id == old
        assert "约定" in pick.title

    def test_recent_packets_are_not_picked(self, store: MemoryStore) -> None:
        _add_old(store, "上周才说的", days=7)
        assert pick_resurface(store.db, store.world_id) is None

    def test_low_importance_is_skipped(self, store: MemoryStore) -> None:
        _add_old(store, "不重要的小事", days=60, importance=0.3)
        assert pick_resurface(store.db, store.world_id) is None

    def test_frequently_mentioned_is_skipped(self, store: MemoryStore) -> None:
        _add_old(store, "常提到的事", days=60, hit_count=8)
        assert pick_resurface(store.db, store.world_id) is None

    def test_weekly_cap(self, store: MemoryStore) -> None:
        _add_old(store, "一条旧事", days=60)
        for _ in range(3):
            note_resurface(store.db, store.world_id, 999)
        assert pick_resurface(store.db, store.world_id, weekly_max=3) is None

    def test_sixty_day_repeat_guard(self, store: MemoryStore) -> None:
        first = _add_old(store, "第一条", days=90)
        second = _add_old(store, "第二条", days=80)
        note_resurface(store.db, store.world_id, first)

        pick = pick_resurface(store.db, store.world_id)

        assert pick is not None
        assert pick.id == second

    def test_unresolved_is_carried_into_prompt(self, store: MemoryStore) -> None:
        _add_old(store, "没说完的事", days=60, unresolved=["下次要问他结果"])
        pick = pick_resurface(store.db, store.world_id)

        assert pick is not None
        assert "下次要问他结果" in pick.prompt_line()


class TestLog:
    def test_note_and_recent(self, store: MemoryStore) -> None:
        packet = _add_old(store, "记一笔", days=60)
        note_resurface(store.db, store.world_id, packet)

        rows = recent_resurfaces(store.db, store.world_id)
        assert rows and rows[0]["packet_id"] == packet

    def test_prompt_line_includes_date(self, store: MemoryStore) -> None:
        _add_old(store, "有日期的事", days=60)
        pick = pick_resurface(store.db, store.world_id)
        assert pick is not None and "2026-08-01" in pick.prompt_line()


class TestPipelineHint:
    def _pipeline(self):
        from datetime import time as dt_time

        from app.core.clock import Clock
        from app.llm.pipeline import DialogPipeline

        pipeline = DialogPipeline.__new__(DialogPipeline)
        pipeline.settings = SimpleNamespace(resurface_enabled=True, resurface_weekly_max=3)
        pipeline.clock = Clock("Asia/Shanghai", dt_time(0, 30), dt_time(7, 30))
        return pipeline

    def test_hint_is_added_after_a_long_gap(self, tmp_path) -> None:
        from app.qq.models import IncomingMessage

        pipeline = self._pipeline()
        message = IncomingMessage(
            message_id=1, user_id=100, self_id=200, message_type="private",
            text="在吗", segments=[], images=[], sender_name="小林", timestamp=0,
        )

        db = Database(tmp_path / "r.db")
        try:
            store = MemoryStore(db, "w1")
            episode_id = _add_old(store, "很久以前的事", days=60)
            stack = SimpleNamespace(db=db, world_id="w1")
            history = SimpleNamespace(
                last_user_at=lambda _cid: datetime.now() - timedelta(hours=5)
            )

            hint = pipeline._resurface(stack, message, history)

            assert "突然想起" in hint
            assert "很久以前的事" in hint
            assert recent_resurfaces(db, "w1")[0]["packet_id"] == episode_id
        finally:
            db.close()

    def test_no_hint_when_just_talked(self, tmp_path) -> None:
        from app.qq.models import IncomingMessage

        pipeline = self._pipeline()
        message = IncomingMessage(
            message_id=1, user_id=100, self_id=200, message_type="private",
            text="在吗", segments=[], images=[], sender_name="小林", timestamp=0,
        )

        db = Database(tmp_path / "r2.db")
        try:
            stack = SimpleNamespace(db=db, world_id="w1")
            history = SimpleNamespace(
                last_user_at=lambda _cid: datetime.now() - timedelta(minutes=10)
            )
            assert pipeline._resurface(stack, message, history) == ""
        finally:
            db.close()
