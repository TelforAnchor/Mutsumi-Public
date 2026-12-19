"""生活线：默认六条、到期推进、标记物、待分享池。"""

from __future__ import annotations

from datetime import datetime, timedelta

from app.life.threads import (
    DEFAULT_THREADS,
    THREAD_TEMPLATES,
    add_anchor,
    advance_due,
    anchors_for,
    create_thread,
    delete_thread,
    ensure_defaults,
    list_threads,
    mark_shared,
    mark_shared_for_text,
    pending_shares,
    restore_defaults,
)
from app.memory.db import Database


def _now() -> datetime:
    return datetime(2026, 10, 20, 12, 0, 0)


def _thread_row(db: Database, key: str) -> dict:
    row = db.query_one("SELECT * FROM life_threads WHERE key = ?", (key,))
    assert row is not None
    return dict(row)


class TestDefaults:
    def test_six_default_threads(self, db: Database) -> None:
        created = ensure_defaults(db, now=_now())
        assert created == len(DEFAULT_THREADS)
        keys = {thread.key for thread in list_threads(db)}
        assert keys == {"cucumber", "guitar", "piano", "ballet", "school", "reading"}

    def test_idempotent(self, db: Database) -> None:
        ensure_defaults(db, now=_now())
        assert ensure_defaults(db, now=_now()) == 0
        assert len(list_threads(db)) == len(DEFAULT_THREADS)

    def test_no_horror_anywhere(self) -> None:
        payload = " ".join(
            f"{spec.title}{stage.name}{stage.ask}" for spec in DEFAULT_THREADS for stage in spec.stages
        )
        assert "恐怖" not in payload


class TestAdvance:
    def test_due_thread_moves_one_stage(self, db: Database) -> None:
        ensure_defaults(db, now=_now())
        db.execute(
            "UPDATE life_threads SET next_at = ? WHERE key = 'cucumber'",
            ((_now() - timedelta(minutes=1)).isoformat(timespec="seconds"),),
        )

        events = advance_due(db, now=_now())

        row = _thread_row(db, "cucumber")
        assert row["stage"] == "发芽"
        assert row["stage_index"] == 1
        assert any("发芽" in event.note for event in events)
        assert row["next_at"] > _now().isoformat(timespec="seconds")

    def test_future_thread_is_not_advanced(self, db: Database) -> None:
        ensure_defaults(db, now=_now())
        before = _thread_row(db, "cucumber")

        assert advance_due(db, now=_now()) == []
        assert _thread_row(db, "cucumber")["stage"] == before["stage"]

    def test_harvest_keeps_same_plant_for_another_crop(self, db: Database) -> None:
        ensure_defaults(db, now=_now())
        db.execute(
            "UPDATE life_threads SET stage_index = 5, stage = '采摘', next_at = ?"
            " WHERE key = 'cucumber'",
            ((_now() - timedelta(minutes=1)).isoformat(timespec="seconds"),),
        )

        events = advance_due(db, now=_now())

        row = _thread_row(db, "cucumber")
        assert row["status"] == "active"
        assert row["stage"] == "结果"
        assert row["cycle_no"] == 1
        assert events and "这一株" in events[0].note

    def test_paused_thread_is_skipped(self, db: Database) -> None:
        ensure_defaults(db, now=_now())
        db.execute(
            "UPDATE life_threads SET paused = 1, next_at = ? WHERE key = 'guitar'",
            ((_now() - timedelta(days=1)).isoformat(timespec="seconds"),),
        )

        advance_due(db, now=_now())

        assert _thread_row(db, "guitar")["stage_index"] == 0


class TestUserThreads:
    def test_create_cooking_thread(self, db: Database) -> None:
        thread_id = create_thread(db, THREAD_TEMPLATES["cooking"], now=_now())

        thread = next(item for item in list_threads(db) if item.id == thread_id)
        assert thread.title == "学做饭"
        assert thread.stage == "挑菜谱"

    def test_create_is_idempotent(self, db: Database) -> None:
        first = create_thread(db, THREAD_TEMPLATES["cooking"], now=_now())
        second = create_thread(db, THREAD_TEMPLATES["cooking"], now=_now())
        assert first == second


class TestAnchors:
    def test_anchor_is_unique_and_renameable(self, db: Database) -> None:
        thread_id = create_thread(db, THREAD_TEMPLATES["cooking"], now=_now())

        first = add_anchor(db, thread_id, name="小绿", now=_now())
        second = add_anchor(db, thread_id, name="小绿", named_by="user", now=_now())

        assert first == second
        anchors = anchors_for(db, thread_id)
        assert len(anchors) == 1
        assert anchors[0]["named_by"] == "user"

    def test_blank_anchor_is_ignored(self, db: Database) -> None:
        assert add_anchor(db, 1, name="   ") is None


class TestSharePool:
    def test_advance_events_are_pending_until_shared(self, db: Database) -> None:
        ensure_defaults(db, now=_now())
        db.execute(
            "UPDATE life_threads SET next_at = ? WHERE key = 'cucumber'",
            ((_now() - timedelta(minutes=1)).isoformat(timespec="seconds"),),
        )
        advance_due(db, now=_now())

        pending = pending_shares(db)
        assert pending and pending[0].thread_title == "阳台的黄瓜"

        mark_shared(db, [event.id for event in pending])

        assert pending_shares(db) == []


class TestShareByText:
    def _advance(self, db: Database) -> list:
        ensure_defaults(db, now=_now())
        db.execute(
            "UPDATE life_threads SET next_at = ? WHERE key = 'cucumber'",
            ((_now() - timedelta(minutes=1)).isoformat(timespec="seconds"),),
        )
        advance_due(db, now=_now())
        return pending_shares(db)

    def test_mentioned_event_is_marked_shared(self, db: Database) -> None:
        events = self._advance(db)

        mark_shared_for_text(db, events, "今天黄瓜发芽了")

        remaining = pending_shares(db)
        assert all("发芽" not in event.note for event in remaining)
        assert all(not event.shared for event in remaining)

    def test_unrelated_reply_keeps_event_pending(self, db: Database) -> None:
        events = self._advance(db)

        mark_shared_for_text(db, events, "嗯，我在练琴")

        assert any("发芽" in event.note for event in pending_shares(db))


class TestDeleteIsPermanent:
    def test_deleted_thread_is_not_resurrected(self, db: Database) -> None:
        ensure_defaults(db)
        thread = list_threads(db)[0]

        assert delete_thread(db, thread.id) is True
        assert len(list_threads(db)) == 5

        ensure_defaults(db)  # 等价于后台再次打开页面

        assert len(list_threads(db)) == 5

    def test_restore_brings_defaults_back(self, db: Database) -> None:
        ensure_defaults(db)
        thread = list_threads(db)[0]
        delete_thread(db, thread.id)

        created = restore_defaults(db)

        assert created == 1
        assert len(list_threads(db)) == 6

    def test_delete_keeps_ledger_events(self, db: Database) -> None:
        ensure_defaults(db)
        thread = list_threads(db)[0]
        db.execute(
            "INSERT INTO life_events(thread_id, at, kind, note, shareable, shared, created_at)"
            " VALUES(?,?,?,?,1,0,?)",
            (thread.id, "2026-10-20T12:00:00", "note", "旧账", "2026-10-20T12:00:00"),
        )

        delete_thread(db, thread.id)

        row = db.query_one("SELECT thread_id, note FROM life_events WHERE note = '旧账'")
        assert row is not None and row["thread_id"] is None
