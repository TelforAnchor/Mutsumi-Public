"""GC v2：使用锁定、保护期、语义聚类与来源校验。"""

from __future__ import annotations

from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from app.memory.cluster import cluster_candidates
from app.memory.gc import _persist_group, run_gc, select_candidates
from app.memory.store import MemoryStore
from app.memory.usage import auto_lock_high_use, ensure_usage_columns


def _settings(**overrides):
    base = dict(
        max_active_packets=3,
        memory_storage_budget_gb=0,
        packet_gc_after_days=30,
        gc_min_age_days=30,
        gc_min_idle_days=14,
        gc_lock_retrieved_threshold=30,
        gc_lock_injected_threshold=10,
        gc_lock_used_threshold=3,
        gc_max_groups=3,
        max_fuzzy_packets=20,
    )
    base.update(overrides)
    return SimpleNamespace(**base)


def _episode(store: MemoryStore, title: str, *, days: int = 40, tags: list[str] | None = None) -> int:
    episode_id = store.add_episode(
        day="2026-08-01",
        time_of_day="晚上",
        title=title,
        summary=f"{title}，很普通的一次聊天。",
        tags=tags or ["日常"],
        importance=0.4,
    )
    stamp = (datetime.now() - timedelta(days=days)).isoformat(timespec="seconds")
    store.db.execute("UPDATE episodes SET created_at = ? WHERE id = ?", (stamp, episode_id))
    return episode_id


class TestUsageLock:
    def test_high_use_is_locked_and_excluded(self, store: MemoryStore) -> None:
        episode_id = _episode(store, "被反复读取的一次聊天")
        store.db.execute(
            "UPDATE episodes SET retrieved_count = 30, injected_count = 10 WHERE id = ?",
            (episode_id,),
        )

        locked = auto_lock_high_use(store, _settings())

        assert locked == 1
        row = store.db.query_one("SELECT pinned, lock_reason FROM episodes WHERE id = ?", (episode_id,))
        assert row is not None and int(row["pinned"]) == 1
        assert "高频" in row["lock_reason"]
        assert select_candidates(store, after_days=30, settings=_settings()) == []

    def test_recent_injection_protects_old_packet(self, store: MemoryStore) -> None:
        episode_id = _episode(store, "很久以前但最近注入")
        store.db.execute(
            "UPDATE episodes SET last_injected_at = ? WHERE id = ?",
            (datetime.now().isoformat(timespec="seconds"), episode_id),
        )

        assert select_candidates(store, after_days=30, settings=_settings()) == []

    def test_usage_columns_are_additive(self, store: MemoryStore) -> None:
        assert ensure_usage_columns(store.db) == []
        row = store.db.query_one("SELECT retrieved_count, injected_count FROM episodes LIMIT 1")
        assert row is None or int(row["retrieved_count"]) >= 0


class _FakeModels:
    def is_available(self, name: str) -> bool:
        return name == "summarize"

    async def chat(self, *args, **kwargs):
        raise AssertionError("small DB must not call model")


class TestStorageBudget:
    def test_ten_gb_budget_does_not_trigger_at_small_db(self, store: MemoryStore) -> None:
        _episode(store, "旧记忆 1")
        _episode(store, "旧记忆 2")
        _episode(store, "旧记忆 3")

        report = __import__("asyncio").run(
            run_gc(store, _FakeModels(), _settings(max_active=1, memory_storage_budget_gb=10))
        )

        assert report.triggered is False
        assert report.pending is False


class TestClustering:
    def test_shared_secondary_tag_groups_even_if_first_tag_differs(self) -> None:
        rows = [
            {"id": 1, "title": "黄瓜 1", "tags_json": '["日常","黄瓜"]', "people_json": "[]",
             "event_elements": "{}", "content_link_ids": "[]", "created_at": "2026-08-01T20:00:00"},
            {"id": 2, "title": "黄瓜 2", "tags_json": '["吉他","黄瓜"]', "people_json": "[]",
             "event_elements": "{}", "content_link_ids": "[]", "created_at": "2026-08-02T20:00:00"},
            {"id": 3, "title": "黄瓜 3", "tags_json": '["浇水","黄瓜"]', "people_json": "[]",
             "event_elements": "{}", "content_link_ids": "[]", "created_at": "2026-08-03T20:00:00"},
        ]
        groups = cluster_candidates(rows)
        assert len(groups) == 1
        assert {row["id"] for row in groups[0]} == {1, 2, 3}


class TestSourceValidation:
    def test_unknown_source_ids_are_rejected_before_archive(self, store: MemoryStore) -> None:
        ids = [_episode(store, f"普通 {index}") for index in range(3)]
        group = [
            {"id": episode_id, "title": f"普通 {index}", "tags_json": '["日常"]'}
            for index, episode_id in enumerate(ids)
        ]
        with pytest.raises(ValueError, match="source_ids"):
            _persist_group(
                store,
                group,
                {"title": "坏合并", "summary": "不该写入", "source_ids": [999]},
            )
        assert store.db.scalar("SELECT COUNT(*) FROM episodes WHERE source = 'gc'") == 0
        assert all(
            int(store.db.scalar("SELECT archived FROM episodes WHERE id = ?", (episode_id,))) == 0
            for episode_id in ids
        )
