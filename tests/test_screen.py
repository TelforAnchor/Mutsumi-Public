"""窥屏：窗口名、文字印象、去重、保留天数、prompt 注入。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from types import SimpleNamespace

from app.memory.db import Database
from app.screen import ScreenWatcher


@dataclass
class FakeVisionResult:
    description: str = ""
    error: str = ""


class FakeVision:
    def __init__(self, description: str = "一个男生在看吉他谱") -> None:
        self.description = description
        self.calls: list[bytes] = []

    async def describe_bytes(self, data: bytes) -> FakeVisionResult:
        self.calls.append(data)
        return FakeVisionResult(description=self.description)


def _settings(**overrides):
    base = {
        "screen_watch_enabled": True,
        "screen_capture_enabled": True,
        "screen_keep_days": 14,
    }
    base.update(overrides)
    return SimpleNamespace(**base)


def _watcher(db: Database, *, vision=None, settings=None, capture=None, foreground=None, store=None):
    return ScreenWatcher(
        db,
        settings or _settings(),
        vision=vision,
        capture=capture or (lambda: b"jpeg-bytes"),
        foreground=foreground or (lambda: ("吉他谱 - 图片查看器", "Photos")),
        store=store,
    )


class TestObserve:
    async def test_disabled_returns_empty(self, db: Database) -> None:
        watcher = _watcher(db, settings=_settings(screen_watch_enabled=False))
        assert await watcher.observe() == ""

    async def test_description_and_storage(self, db: Database) -> None:
        vision = FakeVision()
        watcher = _watcher(db, vision=vision)

        line = await watcher.observe()

        assert "Photos" in line
        assert "吉他谱" in line
        assert "一个男生在看吉他谱" in line
        assert vision.calls == [b"jpeg-bytes"]
        row = db.query_one("SELECT app, title, description FROM screen_observations")
        assert row is not None
        assert row["app"] == "Photos"
        event = db.query_one("SELECT kind FROM life_events WHERE kind = 'observation'")
        assert event is not None

    async def test_same_window_is_deduped(self, db: Database) -> None:
        watcher = _watcher(db, vision=FakeVision())

        await watcher.observe()
        await watcher.observe()

        assert len(db.query("SELECT id FROM screen_observations")) == 1

    async def test_without_capture_uses_window_only(self, db: Database) -> None:
        vision = FakeVision()
        watcher = _watcher(
            db, vision=vision, settings=_settings(screen_capture_enabled=False)
        )

        line = await watcher.observe()

        assert "Photos" in line
        assert vision.calls == []
        assert "一个男生在看吉他谱" not in line
        assert "仅有窗口信息" in line

    async def test_old_observations_are_pruned(self, db: Database) -> None:
        db.execute(
            "INSERT INTO screen_observations(at, app, title, description)"
            " VALUES(?,?,?,?)",
            ((datetime.now() - timedelta(days=20)).isoformat(timespec="seconds"), "Old", "旧窗口", "旧"),
        )
        watcher = _watcher(db, vision=FakeVision(), settings=_settings(screen_keep_days=14))

        await watcher.observe()

        rows = db.query("SELECT app FROM screen_observations")
        assert [row["app"] for row in rows] == ["Photos"]


class TestPrompt:
    def test_dynamic_block_does_not_inject_a_stale_observation(self, db: Database) -> None:
        import asyncio
        from datetime import time as dt_time

        from app.core.clock import Clock
        from app.llm.pipeline import DialogPipeline
        from app.qq.models import IncomingMessage

        watcher = _watcher(db, vision=FakeVision())
        asyncio.run(watcher.observe())

        pipeline = DialogPipeline.__new__(DialogPipeline)
        pipeline.clock = Clock("Asia/Shanghai", dt_time(0, 30), dt_time(7, 30))
        pipeline.screen = watcher
        pipeline.weather = None

        class FakeHistory:
            def last_user_at(self, _cid):
                return None

        message = IncomingMessage(
            message_id=1, user_id=100, self_id=200, message_type="private",
            text="在吗", segments=[], images=[], sender_name="小林", timestamp=0,
        )
        block = pipeline._dynamic_block(
            message, recalled="", history=FakeHistory(), recent=[]
        )

        assert "Photos" not in block


class TestScreenMemory:
    async def test_screen_impression_is_packed_as_episode(self, db: Database) -> None:
        from app.memory.store import MemoryStore

        store = MemoryStore(db)
        watcher = _watcher(db, vision=FakeVision(), store=store)
        await watcher.observe()

        row = db.query_one(
            "SELECT title, summary, source, tags_json FROM episodes WHERE source = 'screen'"
        )
        assert row is not None
        assert row["title"] == "屏幕印象"
        assert "吉他谱" in row["summary"]
        assert "屏幕印象" in row["tags_json"]
