"""远期记忆 GC：阈值、豁免、压缩写回、模型失败兜底。"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any

from app.llm.client import ChatResult
from app.memory.gc import count_active, load_pending, run_gc, select_candidates
from app.memory.store import MemoryStore


class FakeModels:
    def __init__(self, *, text: str = "", fail: bool = False, available: bool = True) -> None:
        self.text = text or json.dumps(
            {
                "title": "八月的几次闲聊",
                "summary": "那段时间他常在下班后找我说话，具体聊了什么已经有些模糊。",
                "thoughts": "记得那种每天都能说上两句的安心。",
                "tags": ["日常", "陪伴"],
                "importance": 0.4,
            },
            ensure_ascii=False,
        )
        self.fail = fail
        self.available = available
        self.calls = 0

    def is_available(self, name: str) -> bool:
        return self.available and name == "summarize"

    async def chat(self, name: str, messages: list[dict[str, Any]], **kwargs: Any) -> ChatResult:
        self.calls += 1
        if self.fail:
            raise RuntimeError("model down")
        # 测试替身：从用户消息里的 id=... 取回本组来源，模拟真实模型返回 source_ids
        import re

        text = self.text
        if "source_ids" not in text:
            ids = [int(value) for value in re.findall(r"id=(\d+)", str(messages[-1].get("content", "")))]
            if ids:
                payload = json.loads(text)
                payload["source_ids"] = ids
                text = json.dumps(payload, ensure_ascii=False)
        return ChatResult(text=text, model="fake")


def _settings(*, max_active: int = 3, after_days: int = 14, groups: int = 2) -> SimpleNamespace:
    return SimpleNamespace(
        max_active_packets=max_active,
        packet_gc_after_days=after_days,
        gc_max_groups=groups,
    )


def _old_episode(
    store: MemoryStore,
    title: str,
    *,
    tag: str = "日常",
    importance: float = 0.4,
    pinned: bool = False,
    hit_count: int = 0,
    days: int = 40,
) -> int:
    episode_id = store.add_episode(
        day="2026-08-01",
        time_of_day="晚上",
        title=title,
        summary=f"{title}，很普通的一次聊天。",
        tags=[tag],
        importance=importance,
        pinned=pinned,
    )
    stamp = (datetime.now() - timedelta(days=days)).isoformat(timespec="seconds")
    store.db.execute(
        "UPDATE episodes SET created_at = ?, hit_count = ? WHERE id = ?",
        (stamp, hit_count, episode_id),
    )
    return episode_id


class TestSelection:
    def test_below_threshold_does_not_trigger(self, store: MemoryStore) -> None:
        _old_episode(store, "一条")
        _old_episode(store, "两条")

        report = _run(store, FakeModels(), _settings(max_active=10))

        assert report.triggered is False
        assert report.archived == 0

    def test_exemptions_are_never_picked(self, store: MemoryStore) -> None:
        _old_episode(store, "固定的", pinned=True)
        _old_episode(store, "重要的", importance=0.9)
        _old_episode(store, "常被提起的", hit_count=30)
        _old_episode(store, "新鲜的", days=1)

        picked = select_candidates(store, after_days=14)
        titles = {row["title"] for row in picked}

        assert titles == set()

    def test_threshold_counts_only_active_level0(self, store: MemoryStore) -> None:
        _old_episode(store, "普通")
        store.add_episode(
            day="2026-08-01",
            time_of_day="",
            title="模糊包",
            summary="模糊",
            compression_level=1,
        )
        assert count_active(store) == 1


class TestCompression:
    async def test_group_is_merged_and_originals_archived(self, store: MemoryStore) -> None:
        ids = [_old_episode(store, f"日常 {index}") for index in range(4)]
        models = FakeModels()

        report = await run_gc(store, models, _settings(max_active=2), confirmed=True)

        assert report.triggered is True
        assert report.merged == 1
        assert report.archived == len(ids)
        assert models.calls == 1

        archived = {
            int(row["id"]): int(row["archived"])
            for row in store.db.query("SELECT id, archived FROM episodes")
        }
        assert all(archived[episode_id] == 1 for episode_id in ids)

        merged = store.db.query_one(
            "SELECT * FROM episodes WHERE compression_level = 1 AND source = 'gc'"
        )
        assert merged is not None
        assert json.loads(merged["content_link_ids"]) == ids
        assert int(merged["archived"]) == 0
        assert "八月" in merged["title"]

    async def test_model_failure_keeps_originals(self, store: MemoryStore) -> None:
        ids = [_old_episode(store, f"日常 {index}") for index in range(3)]

        report = await run_gc(store, FakeModels(fail=True), _settings(max_active=1), confirmed=True)

        assert report.triggered is True
        assert report.failed >= 1
        assert report.archived == 0
        for episode_id in ids:
            row = store.db.query_one("SELECT archived FROM episodes WHERE id = ?", (episode_id,))
            assert row is not None and int(row["archived"]) == 0

    async def test_missing_model_skips_without_losing_data(self, store: MemoryStore) -> None:
        _old_episode(store, "一")
        _old_episode(store, "二")
        _old_episode(store, "三")

        report = await run_gc(store, FakeModels(available=False), _settings(max_active=1), confirmed=True)

        assert report.triggered is True
        assert report.archived == 0

    async def test_max_groups_limits_work_per_run(self, store: MemoryStore) -> None:
        for tag in ("黄瓜", "吉他"):
            for index in range(3):
                _old_episode(store, f"{tag} {index}", tag=tag)

        report = await run_gc(store, FakeModels(), _settings(max_active=1, groups=1), confirmed=True)

        assert report.groups == 1
        assert report.merged == 1
        assert report.archived == 3


class TestPendingConfirmation:
    def test_over_limit_without_confirmation_does_not_compress(self, store: MemoryStore) -> None:
        ids = [_old_episode(store, f"日常 {index}") for index in range(4)]

        report = asyncio.run(run_gc(store, FakeModels(), _settings(max_active=2)))

        assert report.triggered is True
        assert report.pending is True
        assert report.archived == 0
        assert load_pending(store) is not None
        for episode_id in ids:
            row = store.db.query_one("SELECT archived FROM episodes WHERE id = ?", (episode_id,))
            assert row is not None and int(row["archived"]) == 0

    def test_confirm_clears_pending_after_compression(self, store: MemoryStore) -> None:
        [_old_episode(store, f"日常 {index}") for index in range(4)]
        import asyncio

        first = asyncio.run(run_gc(store, FakeModels(), _settings(max_active=2)))
        assert first.pending is True
        second = asyncio.run(
            run_gc(store, FakeModels(), _settings(max_active=2), confirmed=True)
        )
        assert second.merged == 1
        assert load_pending(store) is None


def _run(store: MemoryStore, models: FakeModels, settings: SimpleNamespace) -> Any:
    import asyncio

    return asyncio.run(run_gc(store, models, settings, confirmed=True))


async def test_write_failure_rolls_back_whole_group(store, monkeypatch):
    for index in range(4):
        _old_episode(store, f"日常 {index}")
    before = [dict(row) for row in store.db.query("SELECT * FROM episodes ORDER BY id")]
    revision = store.db.revision()
    original = store.db.execute
    archived = 0

    def failing_execute(sql, params=()):
        nonlocal archived
        if "UPDATE episodes SET archived = 1" in sql:
            archived += 1
            if archived == 2:
                raise RuntimeError("simulated disk failure")
        return original(sql, params)

    monkeypatch.setattr(store.db, "execute", failing_execute)
    report = await run_gc(store, FakeModels(), _settings(max_active=1), confirmed=True)
    assert report.failed == 1
    assert report.archived == 0
    assert [dict(row) for row in store.db.query("SELECT * FROM episodes ORDER BY id")] == before
    assert store.db.revision() == revision
