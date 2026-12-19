"""生活运行时：作息同步、人工覆盖、启动补偿、情绪半衰期、关闭落盘。"""

from __future__ import annotations

from datetime import datetime, timedelta
from types import SimpleNamespace

from app.life.runtime import META_LAST_ACTIVE, LifeRuntime
from app.memory.db import Database
from app.memory.state import StateStore


class FakeMemory:
    def __init__(self, db: Database, worlds: list[str]) -> None:
        self.db = db
        self.stacks = [SimpleNamespace(db=db, world_id=world, state=StateStore(db, world),
                                       all_world_stacks=self.all_world_stacks) for world in worlds]

    def all_world_stacks(self) -> list[SimpleNamespace]:
        return self.stacks


def _settings(*, enabled: bool = True, templates: bool = False) -> SimpleNamespace:
    return SimpleNamespace(
        life_schedule_enabled=enabled,
        life_schedule_templates_enabled=templates,
        life_tick_minutes=5,
        emotion_half_life_minutes=180,
    )


def _at(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 10, day, hour, minute)


class TestTick:
    def test_schedule_is_synced_to_every_world(self, tmp_path) -> None:
        db = Database(tmp_path / "m.db")
        try:
            memory = FakeMemory(db, ["w1", "w2"])
            runtime = LifeRuntime(settings=_settings(), memory=memory, data_dir=tmp_path)

            report = runtime.tick(now=_at(21, 19, 0))  # 周三 19:00，钢琴课

            assert "钢琴课" in report.activity
            assert report.worlds == 2
            for stack in memory.stacks:
                state = stack.state.get()
                assert state.activity == "钢琴课"
                assert "琴房" in state.location
                assert state.is_free is False
                assert state.slot_key.endswith(":1830")
        finally:
            db.close()

    def test_manual_activity_survives_same_slot(self, tmp_path) -> None:
        db = Database(tmp_path / "m.db")
        try:
            memory = FakeMemory(db, ["w1"])
            state = memory.stacks[0].state
            runtime = LifeRuntime(settings=_settings(), memory=memory, data_dir=tmp_path)
            runtime.tick(now=_at(21, 19, 0))

            state.set_activity("临时在整理谱子")
            runtime.tick(now=_at(21, 19, 20))

            assert state.get().activity == "临时在整理谱子"
        finally:
            db.close()

    def test_slot_change_updates_activity(self, tmp_path) -> None:
        db = Database(tmp_path / "m.db")
        try:
            memory = FakeMemory(db, ["w1"])
            runtime = LifeRuntime(settings=_settings(), memory=memory, data_dir=tmp_path)
            runtime.tick(now=_at(21, 19, 0))

            runtime.tick(now=_at(21, 21, 30))

            assert memory.stacks[0].state.get().activity != "钢琴课"
        finally:
            db.close()

    def test_disabled_does_not_touch_state(self, tmp_path) -> None:
        db = Database(tmp_path / "m.db")
        try:
            memory = FakeMemory(db, ["w1"])
            runtime = LifeRuntime(settings=_settings(enabled=False), memory=memory, data_dir=tmp_path)

            runtime.tick(now=_at(21, 19, 0))

            assert memory.stacks[0].state.get().activity == ""
        finally:
            db.close()


class TestStartupShutdown:
    def test_device_absence_does_not_imply_rejection(self, tmp_path) -> None:
        db = Database(tmp_path / "m.db")
        try:
            memory = FakeMemory(db, ["w1"])
            db.set_meta(META_LAST_ACTIVE, (_at(19, 12, 0)).isoformat(timespec="seconds"))
            runtime = LifeRuntime(settings=_settings(), memory=memory, data_dir=tmp_path)

            report = runtime.startup(now=_at(21, 12, 0))

            state = memory.stacks[0].state.get()
            assert report.offline_minutes == 2 * 24 * 60
            assert state.tension_level == 25
            assert state.sub_mood == ""
        finally:
            db.close()

    def test_short_absence_keeps_tension(self, tmp_path) -> None:
        db = Database(tmp_path / "m.db")
        try:
            memory = FakeMemory(db, ["w1"])
            db.set_meta(META_LAST_ACTIVE, (_at(21, 11, 0)).isoformat(timespec="seconds"))
            runtime = LifeRuntime(settings=_settings(), memory=memory, data_dir=tmp_path)

            runtime.startup(now=_at(21, 12, 0))

            assert memory.stacks[0].state.get().tension_level == 25
        finally:
            db.close()

    def test_shutdown_records_last_active(self, tmp_path) -> None:
        db = Database(tmp_path / "m.db")
        try:
            memory = FakeMemory(db, ["w1"])
            runtime = LifeRuntime(settings=_settings(), memory=memory, data_dir=tmp_path)

            runtime.shutdown(now=_at(21, 23, 0))

            assert db.get_meta(META_LAST_ACTIVE) == _at(21, 23, 0).isoformat(timespec="seconds")
        finally:
            db.close()


class TestEmotionDecay:
    def test_half_life_halves_mood(self, tmp_path) -> None:
        db = Database(tmp_path / "m.db")
        try:
            state = StateStore(db, "w1")
            state.patch(mood=80.0, mood_baseline=0.0, half_life_minutes=180)
            three_hours_ago = (datetime.now() - timedelta(hours=3)).isoformat(timespec="seconds")
            db.execute(
                "UPDATE state SET mood_updated_at = ?, intensity = 90 WHERE world_id = 'w1'",
                (three_hours_ago,),
            )

            state.decay_emotion()

            after = state.get()
            assert 35 <= after.mood <= 45, after.mood
            assert after.intensity < 90
        finally:
            db.close()


class TestLifeThreadsIntegration:
    def test_tick_creates_defaults_and_advances_due(self, tmp_path) -> None:
        db = Database(tmp_path / "m.db")
        try:
            memory = FakeMemory(db, ["w1"])
            runtime = LifeRuntime(settings=_settings(), memory=memory, data_dir=tmp_path)
            runtime.tick(now=_at(21, 12, 0))

            assert db.scalar("SELECT COUNT(*) FROM life_threads", default=0) == 6

            db.execute(
                "UPDATE life_threads SET next_at = ? WHERE key = 'cucumber'",
                ((_at(21, 11, 0)).isoformat(timespec="seconds"),),
            )
            report = runtime.tick(now=_at(21, 12, 0))

            assert report.events >= 1
            row = db.query_one("SELECT stage FROM life_threads WHERE key = 'cucumber'")
            assert row is not None and row["stage"] == "发芽"
        finally:
            db.close()


class TestDynamicPlans:
    def test_unexecuted_search_is_still_pending(self, tmp_path) -> None:
        from app.life.threads import add_plan

        db = Database(tmp_path / "m.db")
        try:
            memory = FakeMemory(db, ["w1"])
            runtime = LifeRuntime(settings=_settings(), memory=memory, data_dir=tmp_path)
            add_plan(db, _at(21, 13, 0), "查黄瓜追肥", now=_at(21, 12, 0))

            report = runtime.tick(now=_at(21, 13, 5))

            rows = db.query("SELECT kind, shareable FROM life_events WHERE kind = 'plan_done'")
            assert rows == []
            assert report.events == db.scalar("SELECT COUNT(*) FROM life_events WHERE kind LIKE 'schedule_%'")
            assert db.scalar("SELECT COUNT(*) FROM life_events WHERE kind = 'plan'", default=0) == 1
        finally:
            db.close()


class TestTemplateTick:
    def test_template_switch_sets_phase_background(self, tmp_path) -> None:
        db = Database(tmp_path / "m.db")
        try:
            memory = FakeMemory(db, ["w1"])
            runtime = LifeRuntime(
                settings=_settings(templates=True), memory=memory, data_dir=tmp_path
            )

            report = runtime.tick(now=datetime(2026, 10, 26, 9, 20))

            state = memory.stacks[0].state.get()
            assert report.activity
            assert "第一节课" in state.activity or "上课" in state.activity
            assert state.location == "月之森教室"
            assert state.slot_key.startswith("template:")
        finally:
            db.close()
