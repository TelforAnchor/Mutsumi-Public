"""链式检索：W 扩散、边界、世界隔离、命中计数。"""

from __future__ import annotations

from types import SimpleNamespace

from app.memory.db import Database
from app.memory.profile import ProfileStore
from app.memory.retrieval import Retriever
from app.memory.state import StateStore
from app.memory.store import MemoryStore


def _settings(*, width: int = 1, enabled: bool = True, limit: int = 6) -> SimpleNamespace:
    return SimpleNamespace(
        memory_chain_enabled=enabled,
        read_width_coefficient=width,
        max_inject_packets=limit,
    )


def _add(store: MemoryStore, title: str, *, tags: list[str] | None = None, summary: str = "") -> int:
    return store.add_episode(
        day="2026-10-20",
        time_of_day="晚上",
        title=title,
        summary=summary or f"{title} 的摘要",
        tags=tags or [],
    )


def _retriever(
    store: MemoryStore, profile: ProfileStore, state: StateStore, settings: object | None
) -> Retriever:
    return Retriever(store, profile, state, settings=settings)


async def _ids(retriever: Retriever, query: str = "黄瓜", *, limit: int = 3) -> list[int]:
    result = await retriever.retrieve(query, episode_limit=limit, budget_tokens=2000)
    return [item.id for item in result.episodes]


class TestWidth:
    async def test_w0_does_not_expand(
        self, store: MemoryStore, profile: ProfileStore, state: StateStore
    ) -> None:
        anchor = _add(store, "黄瓜开花了", tags=["黄瓜"])
        _add(store, "晚上练了一会吉他", tags=[])
        result = await _retriever(store, profile, state, _settings(width=0)).retrieve(
            "黄瓜", episode_limit=1, budget_tokens=2000
        )
        assert result.debug["chain"]["width"] == 0
        assert result.debug["chain"]["added"] == 0
        assert [item.id for item in result.episodes] == [anchor]

    async def test_w1_brings_time_neighbour(
        self, store: MemoryStore, profile: ProfileStore, state: StateStore
    ) -> None:
        anchor = _add(store, "黄瓜开花了", tags=["黄瓜"])
        neighbour = _add(store, "晚上练了一会吉他", tags=[])
        far = _add(store, "很晚才睡", tags=[])

        result = await _retriever(store, profile, state, _settings(width=1)).retrieve(
            "黄瓜", episode_limit=1, budget_tokens=2000
        )
        ids = [item.id for item in result.episodes]

        assert anchor in ids
        assert neighbour in ids, "W=1 应该带出时间上相邻的那条"
        assert far not in ids
        assert result.debug["chain"]["added"] >= 1

    async def test_disabled_behaves_like_w0(
        self, store: MemoryStore, profile: ProfileStore, state: StateStore
    ) -> None:
        _add(store, "黄瓜开花了", tags=["黄瓜"])
        _add(store, "晚上练了一会吉他", tags=[])

        result = await _retriever(
            store, profile, state, _settings(width=2, enabled=False)
        ).retrieve("黄瓜", episode_limit=1, budget_tokens=2000)

        assert result.debug["chain"]["width"] == 0
        assert result.debug["chain"]["added"] == 0
        assert len(result.episodes) == 1

    async def test_max_inject_packets_is_a_hard_limit(
        self, store: MemoryStore, profile: ProfileStore, state: StateStore
    ) -> None:
        _add(store, "黄瓜开花了", tags=["黄瓜"])
        for index in range(6):
            _add(store, f"之后的事 {index}", tags=[])

        result = await _retriever(store, profile, state, _settings(width=3, limit=3)).retrieve(
            "黄瓜", episode_limit=1, budget_tokens=4000
        )

        assert len(result.episodes) <= 3
        assert result.debug["chain"]["limit"] == 3

    async def test_chain_never_crosses_worlds(
        self, db: Database
    ) -> None:
        w1 = MemoryStore(db, "w_one")
        w2 = MemoryStore(db, "w_two")
        profile = ProfileStore(db, "w_one")
        state = StateStore(db, "w_one")

        mine = w1.add_episode(day="2026-10-20", time_of_day="", title="黄瓜", summary="黄瓜", tags=["黄瓜"])
        other = w2.add_episode(day="2026-10-20", time_of_day="", title="黄瓜", summary="黄瓜", tags=["黄瓜"])

        result = await _retriever(w1, profile, state, _settings(width=2, limit=8)).retrieve(
            "黄瓜", episode_limit=1, budget_tokens=2000
        )
        ids = [item.id for item in result.episodes]

        assert mine in ids
        assert other not in ids


class TestHitCount:
    async def test_neighbours_get_hit_counted(
        self, store: MemoryStore, profile: ProfileStore, state: StateStore
    ) -> None:
        _add(store, "黄瓜开花了", tags=["黄瓜"])
        neighbour = _add(store, "晚上练了一会吉他", tags=[])
        before = store.get_episode(neighbour)
        assert before is not None

        await _retriever(store, profile, state, _settings(width=1)).retrieve(
            "黄瓜", episode_limit=1, budget_tokens=2000
        )

        after = store.get_episode(neighbour)
        assert after is not None
        assert after.hit_count == before.hit_count + 1


class TestLiveConfig:
    async def test_width_change_applies_next_retrieve(
        self, store: MemoryStore, profile: ProfileStore, state: StateStore
    ) -> None:
        """后台改 W 立即生效（同一 settings 实例，不重建检索器）。"""
        _add(store, "黄瓜开花了", tags=["黄瓜"])
        _add(store, "晚上练了一会吉他", tags=[])
        settings = _settings(width=0)
        retriever = _retriever(store, profile, state, settings)

        first = await retriever.retrieve("黄瓜", episode_limit=1, budget_tokens=2000)
        assert first.debug["chain"]["added"] == 0

        settings.read_width_coefficient = 2
        second = await retriever.retrieve("黄瓜", episode_limit=1, budget_tokens=2000)
        assert second.debug["chain"]["added"] >= 1
