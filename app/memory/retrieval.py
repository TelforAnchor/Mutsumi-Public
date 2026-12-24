"""记忆检索：混合打分 + token 预算截断。

打分公式（权重可在后台调）：

    score = 0.35·语义相似 + 0.20·词法命中 + 0.20·重要度
          + 0.15·时间新鲜度 + 0.10·命中历史·时间新鲜度·词法命中

语义分依赖 embedding 槽位；没配就自动把权重按比例分给其余项——**记忆系统
必须能在没有 embedding 的情况下工作**，否则第一次跑起来就是坏的。
"""

from __future__ import annotations

import json
import math
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

import numpy as np

from app.core.logging import get_logger
from app.memory import text as T
from app.memory.profile import ProfileStore
from app.memory.state import StateStore
from app.memory.store import MemoryStore, blob_to_vec

log = get_logger("memory.retrieval")

Embedder = Callable[[Sequence[str]], Awaitable[list[list[float]]]]

# 中文大约 1 token ≈ 1.5 个字符。用于估算预算，不需要精确。
CHARS_PER_TOKEN = 1.5

DEFAULT_WEIGHTS: dict[str, float] = {
    "semantic": 0.35,
    "lexical": 0.20,
    "importance": 0.20,
    "recency": 0.15,
    "history": 0.10,
}

_PINNED_BOOST = 10.0
_RECENCY_HALFLIFE_DAYS = 30.0
_HIT_SATURATION = 20.0


@dataclass
class RetrievedItem:
    kind: str  # fact / episode
    id: int
    text: str
    importance: float
    created_at: str
    hit_count: int = 0
    pinned: bool = False
    tags: list[str] = field(default_factory=list)
    score: float = 0.0
    components: dict[str, float] = field(default_factory=dict)
    source: str = ""
    day: str = ""
    time_of_day: str = ""
    source_episode_id: int | None = None

    def estimated_tokens(self) -> int:
        return int(len(self.text) / CHARS_PER_TOKEN) + 4


@dataclass
class RetrievalResult:
    facts: list[RetrievedItem] = field(default_factory=list)
    episodes: list[RetrievedItem] = field(default_factory=list)
    pinned: list[dict[str, Any]] = field(default_factory=list)
    profile_text: str = ""
    debug: dict[str, Any] = field(default_factory=dict)
    raw_excerpt: str = ""

    def is_empty(self) -> bool:
        return not (self.facts or self.episodes or self.pinned or self.profile_text)


class VectorIndex:
    MAX_BYTES = 64 * 1024 * 1024

    def __init__(self):
        self.key = None
        self.matrices = {}
        self.nbytes = 0

    def scores(self, store, model, table, query):
        key = (store.world_id, store.db.revision(), model)
        if key != self.key:
            self.matrices.clear()
            self.nbytes = 0
            self.key = key
        cache_key = (table, query.size)
        unit = query / (float(np.linalg.norm(query)) or 1.0)
        result = {}

        def score(ids, matrix):
            sims = np.einsum("ij,j->i", matrix, unit)
            result.update(zip(ids.tolist(), sims.clip(0, 1).tolist(), strict=False))

        if cache_key in self.matrices:
            for block in self.matrices[cache_key]:
                score(*block)
            return result
        blocks = []
        cursor = 0
        full = False
        while rows := store.db.query(
            f"SELECT id,embedding FROM {table} WHERE world_id=? AND archived=0 AND embedding IS NOT NULL AND id>? ORDER BY id LIMIT 512",
            (store.world_id, cursor),
        ):
            cursor = rows[-1]["id"]
            rows = [r for r in rows if len(r["embedding"]) == query.size * 4]
            if not rows:
                continue
            ids = np.array([r["id"] for r in rows], dtype=np.int64)
            matrix = np.array([blob_to_vec(r["embedding"]) for r in rows], dtype=np.float32)
            matrix[~np.isfinite(matrix).all(axis=1)] = 0
            norms = np.linalg.norm(matrix, axis=1)
            matrix /= np.where(norms, norms, 1)[:, None]
            size = matrix.nbytes + ids.nbytes
            if not full and self.nbytes + size <= self.MAX_BYTES:
                blocks.append((ids, matrix))
                self.nbytes += size
            else:
                full = True
            score(ids, matrix)
        if not full:
            self.matrices[cache_key] = blocks
        else:
            self.nbytes -= sum(a.nbytes + b.nbytes for a, b in blocks)
        return result


def fuse(pool, channels):
    scores = {}
    for channel, weight in (("entity", 1.3), ("claim", 1.1), ("vector", 1.0), ("bm25", 1.0), ("graph", 0.6)):
        for rank, key in enumerate(channels[channel], 1):
            scores[key] = scores.get(key, 0) + weight / (60 + rank)
    for item in pool:
        item.components["rrf"] = scores.get(item.id, 0)
        item.score += item.components["rrf"]
    pool.sort(key=lambda item: -item.score)


class Retriever:
    def __init__(
        self,
        store: MemoryStore,
        profile: ProfileStore,
        state: StateStore,
        *,
        embedder: Embedder | None = None,
        weights: dict[str, float] | None = None,
        settings: Any | None = None,
    ) -> None:
        self.store = store
        self.profile = profile
        self.state = state
        self.embedder = embedder
        self.vector_index = VectorIndex()
        self._model = None
        self.base_weights = dict(weights or DEFAULT_WEIGHTS)
        self._query_cache: dict[str, np.ndarray] = {}
        self.last_debug: dict[str, Any] = {}
        # 传 settings 时按实时配置读链式参数（后台改 W 立即生效）
        self.settings = settings

    # ------------------------------------------------------------------ public
    async def retrieve(
        self,
        query: str,
        *,
        fact_limit: int = 12,
        episode_limit: int = 5,
        profile_per_category: int = 8,
        include_profile: bool = True,
        now=None,
        budget_tokens: int = 1600,
        track_usage: bool = True,
        compact: bool = False,
        relevant: bool = False,
        days: tuple[date, date] | None = None,
    ) -> RetrievalResult:
        query = T.normalize(query)
        result = RetrievalResult()
        started = datetime.now()

        import asyncio

        from app.memory.graph import lookup, spread
        from app.memory.temporal import epoch

        stamp = epoch(now)
        model = getattr(self.settings, "llm_embedding_model", "")
        if self._model != model:
            self._model = model
            self._query_cache.clear()
        if include_profile:
            result.pinned = self.store.pinned()
            result.profile_text = self.profile.render_for_prompt(per_category=profile_per_category)
        if compact:
            episode_limit = min(episode_limit, 2)

        def local():
            facts = dict(self.store.search(query, kind="fact", limit=80, days=days)) if query else {}
            episodes = dict(self.store.search(query, kind="episode", limit=40, days=days)) if query else {}
            entities = lookup(self.store.db, self.store.world_id, query) if query and not days else []
            hits = (
                spread(
                    self.store.db,
                    self.store.world_id,
                    [("entity", e["id"]) for e in entities],
                    now=stamp,
                    max_depth=1,
                )
                if entities
                else []
            )
            seeds = sorted(hits, key=lambda h: h["kind"] != "claim")
            links = spread(self.store.db, self.store.world_id, seeds, now=stamp) if hits else []
            return facts, episodes, hits, links

        async def embed():
            try:
                async with asyncio.timeout(3 if relevant else None):
                    return await self._embed_query(query)
            except TimeoutError:
                return None

        query_vector, (lexical_facts, lexical_episodes, hits, links) = await asyncio.gather(
            embed(), asyncio.to_thread(local)
        )

        def channels(kind, lexical, limit):
            scores = (
                self.vector_index.scores(self.store, model, kind + "s", query_vector)
                if query_vector is not None
                else {}
            )
            ranked = sorted((k for k, v in scores.items() if v > 0), key=scores.get, reverse=True)[:limit]
            return scores, dict(
                vector=ranked,
                bm25=list(lexical),
                entity=[h["id"] for h in hits if h["kind"] == kind],
                graph=[h["id"] for h in links if h["kind"] == kind],
                claim=[h["id"] for h in links if h["kind"] == kind and h["path"][0].startswith("claim#")],
            )

        semantic_facts, fc = channels("fact", lexical_facts, 80)
        semantic_episodes, ec = channels("episode", lexical_episodes, 40)
        fact_pool = self._fact_pool(
            dict.fromkeys(k for ids in fc.values() for k in ids), days=days, now=stamp
        )
        episode_pool = self._episode_pool(dict.fromkeys(k for ids in ec.values() for k in ids), days=days)
        weights = self.base_weights
        if query_vector is not None:
            for pool, scores in ((fact_pool, semantic_facts), (episode_pool, semantic_episodes)):
                for item in pool:
                    item.components["semantic"] = scores.get(item.id, 0.0)
        else:
            weights = _renormalize(self.base_weights, drop="semantic")
            for item in (*fact_pool, *episode_pool):
                item.components.pop("semantic", None)

        for item in fact_pool:
            item.components["lexical"] = lexical_facts.get(item.id, 0.0)
        for item in episode_pool:
            item.components["lexical"] = lexical_episodes.get(item.id, 0.0)

        # BM25 的全局 Top-K 可能被大量重复旧短句占满，近期包中的完整线索仍计为直接命中。
        if len(query) >= 2:
            for item in (*fact_pool, *episode_pool):
                if query.casefold() in item.text.casefold():
                    item.components["lexical"] = 1.0

        from app.companion.recollection import current_only

        skip_event = bool(query and not relevant and not days and current_only(query))

        def rank(pool):
            if skip_event:
                return []
            if query and not relevant and not days:
                # Retention is independent of the present cue. Never fill empty slots by popularity.
                pool = [item for item in pool if item.components["lexical"] > 0
                        or item.components.get("semantic", 0) >= .60]
            return self._score_all(pool, weights, relevant=relevant, browsing=not query)

        scored_facts = rank(fact_pool)
        scored_episodes = rank(episode_pool)

        fuse(scored_facts, fc)
        fuse(scored_episodes, ec)
        reserve = 0
        if episode_limit and scored_episodes and (days or scored_episodes[0].pinned
                                                   or scored_episodes[0].source == "main_arc_milestone"):
            reserve = min(scored_episodes[0].estimated_tokens(), budget_tokens // 2)
        result.facts = self._take(scored_facts, fact_limit, budget_tokens - reserve)
        used = sum(item.estimated_tokens() for item in result.facts)
        episode_budget = max(0, budget_tokens - used)
        if not relevant and not compact and self._chain_width() > 0:
            episode_limit = min(episode_limit, int(getattr(self.settings, "max_inject_packets", 6)))
        result.episodes = self._take(scored_episodes, episode_limit, episode_budget)

        if relevant and not include_profile:
            result.facts = scored_facts[:fact_limit]
            result.episodes = scored_episodes[:episode_limit]
        # 链式扩散：W=0 或开关关闭时 **完全不动**，行为与旧版逐条一致。
        chain_debug: dict[str, Any] = {"width": 0, "anchors": len(result.episodes), "added": 0}
        if not days and not relevant and not compact and self._chain_width() > 0 and result.episodes:
            remaining = max(0, episode_budget - sum(item.estimated_tokens() for item in result.episodes))
            result.episodes, chain_debug = self._expand_chain(
                result.episodes, budget=remaining
            )

        if result.episodes and not relevant:
            included = {e.id: e.text for e in result.episodes}
            result.facts = [f for f in result.facts if f.text not in included.get(f.source_episode_id, "")]
            from app.memory.experience import feeling_line

            top = result.episodes[0]
            episode = self.store.get_episode(top.id)
            if episode:
                note = feeling_line(episode.thoughts, query, compressed=episode.compression_level,
                                    important=episode.importance >= .70)
                available = episode_budget - sum(e.estimated_tokens() for e in result.episodes)
                if note and int(len(note) / CHARS_PER_TOKEN) + 1 <= available:
                    top.text += note

        if not relevant:
            from app.memory.summary_review import with_clarification

            for item in (*result.episodes, *result.facts):
                target = item.id if item.kind == "episode" else item.source_episode_id
                item.text = with_clarification(self.store.db, self.store.world_id, target, item.text)

        # 记录检索命中。进入请求与实际引用分别统计。
        if track_usage:
            self.store.record_hits("fact", [item.id for item in result.facts])
            self.store.record_hits("episode", [item.id for item in result.episodes])
        if not compact and not relevant:
            result.raw_excerpt = self._raw_excerpt(query, result.episodes)

        elapsed_ms = (datetime.now() - started).total_seconds() * 1000
        result.debug = {
            "query": T.truncate(query, 80),
            "factPool": len(fact_pool),
            "episodePool": len(episode_pool),
            "semantic": query_vector is not None,
            "semanticCandidates": {"facts": len(semantic_facts), "episodes": len(semantic_episodes)},
            "rawExcerptChars": len(result.raw_excerpt),
            "weights": {key: round(value, 3) for key, value in weights.items()},
            "elapsedMs": round(elapsed_ms, 1),
            "chain": chain_debug,
            "graph_links": links,
            "entities": hits,
            "episodes": [
                {"id": item.id, "score": round(item.score, 4), "source": item.source}
                for item in result.episodes
            ],
            "facts": [
                {
                    "id": item.id,
                    "score": round(item.score, 4),
                    "text": T.truncate(item.text, 60),
                    **{key: round(value, 3) for key, value in item.components.items()},
                }
                for item in result.facts
            ],
        }
        if not relevant:
            self.last_debug = result.debug
        return result

    def _raw_excerpt(self, query: str, episodes: list[RetrievedItem]) -> str:
        """用户追问原话/旧事细节时，读取已召回包的原文；不增加一次模型请求。"""
        if self.settings is None or not episodes or not any(
            word in query for word in ("原话", "原文", "当时怎么说", "那次", "以前说", "之前说", "还记得", "具体经过")
        ):
            return ""
        from app.memory.archive import verify_raw_archive

        excerpts: list[str] = []
        used = 0
        seen: set[str] = set()
        for item in episodes[:2]:
            row = self.store.db.query_one(
                "SELECT e.raw_archive_ref, b.archive_hash FROM episodes e LEFT JOIN consolidation_batches b"
                " ON b.episode_id=e.id AND b.world_id=e.world_id WHERE e.id=? AND e.world_id=?",
                (item.id, self.store.world_id),
            )
            if row is None or not row["raw_archive_ref"] or row["raw_archive_ref"] in seen:
                continue
            seen.add(row["raw_archive_ref"])
            try:
                rows = verify_raw_archive(self.settings.data_dir, row["raw_archive_ref"], digest=row["archive_hash"] or "")
            except (OSError, ValueError, EOFError, UnicodeError):
                log.warning("原文不可读，保留摘要召回: episode=%s", item.id)
                continue
            # Reserve space for the latest status, then render the selected messages in time order.
            block = []
            for raw in reversed(rows[-24:]):
                if raw.get("role") not in {"user", "assistant"}:
                    continue
                text = str(raw.get("content") or "")
                if len(text) > 600:
                    text = "〔长消息未完整覆盖，不据片段判断最终结果〕"
                line = f"- {raw.get('iso', '')} {'他' if raw['role'] == 'user' else '你'}：{text}"
                if used + len(line) > 1800:
                    break
                block.append(line)
                used += len(line)
            excerpts.extend(reversed(block))
        return "\n".join(excerpts)

    # ------------------------------------------------------------------ 候选池
    _POOL_COLUMNS = "id, importance, tags_json, created_at, hit_count, pinned, source"
    _FACT_COLUMNS = f"{_POOL_COLUMNS}, text, source_episode_id, event_at,valid_from,valid_until,expires_at,retracted_at,superseded_by, coalesce(date(event_at,'unixepoch','+8 hours'),(select nullif(day,'') from episodes e where e.id=facts.source_episode_id and e.world_id=facts.world_id),substr(created_at,1,10)) AS event_day"
    _EPISODE_COLUMNS = f"{_POOL_COLUMNS}, day, time_of_day, title, summary, user_state"

    def _fact_pool(
        self, lexical: dict[int, float], *, now=None, days: tuple[date, date] | None = None
    ) -> list[RetrievedItem]:
        from app.memory.temporal import epoch, visible_for_prompt

        stamp = epoch(now)
        if days:
            rows = self.store.db.query(
                f"SELECT {self._FACT_COLUMNS} FROM facts WHERE world_id=? AND archived=0"
                " AND event_day BETWEEN ? AND ? ORDER BY id DESC",
                (self.store.world_id, *(day.isoformat() for day in days)),
            )
            return [_fact_item(row) for row in rows if visible_for_prompt(row, stamp, mode="historical")]
        rows = self.store.db.query(
            f"SELECT {self._FACT_COLUMNS} FROM facts"
            " WHERE world_id=? AND archived=0 AND (pinned=1 OR source='main_arc_milestone'"
            " OR id IN (SELECT id FROM facts WHERE world_id=? AND archived=0 ORDER BY id DESC LIMIT 400))"
            " ORDER BY id DESC",
            (self.store.world_id, self.store.world_id),
        )
        pool = {int(row["id"]): _fact_item(row) for row in rows if visible_for_prompt(row, stamp)}

        missing = [row_id for row_id in lexical if row_id not in pool]
        if missing:
            placeholders = ",".join("?" * len(missing))
            extra = self.store.db.query(
                f"SELECT {self._FACT_COLUMNS} FROM facts"
                f" WHERE world_id = ? AND archived = 0 AND id IN ({placeholders})",
                (self.store.world_id, *missing),
            )
            for row in extra:
                if visible_for_prompt(row, stamp):
                    pool[int(row["id"])] = _fact_item(row)
        return list(pool.values())

    def _episode_pool(self, lexical: dict[int, float], *, days: tuple[date, date] | None = None) -> list[RetrievedItem]:
        if days:
            rows = self.store.db.query(
                f"SELECT {self._EPISODE_COLUMNS} FROM episodes"
                " WHERE world_id=? AND archived=0 AND day BETWEEN ? AND ? ORDER BY day DESC,id DESC",
                (self.store.world_id, *(day.isoformat() for day in days)),
            )
            return [_episode_item(row) for row in rows]
        rows = self.store.db.query(
            f"SELECT {self._EPISODE_COLUMNS} FROM episodes"
            " WHERE world_id=? AND archived=0 AND (pinned=1 OR source='main_arc_milestone'"
            " OR id IN (SELECT id FROM episodes WHERE world_id=? AND archived=0 ORDER BY id DESC LIMIT 150))"
            " ORDER BY id DESC",
            (self.store.world_id, self.store.world_id),
        )
        pool = {int(row["id"]): _episode_item(row) for row in rows}

        missing = [row_id for row_id in lexical if row_id not in pool]
        if missing:
            placeholders = ",".join("?" * len(missing))
            extra = self.store.db.query(
                f"SELECT {self._EPISODE_COLUMNS} FROM episodes"
                f" WHERE world_id = ? AND archived = 0 AND id IN ({placeholders})",
                (self.store.world_id, *missing),
            )
            for row in extra:
                pool[int(row["id"])] = _episode_item(row)
        return list(pool.values())

    # ---------------------------------------------------------------- 链式扩散
    def _chain_width(self) -> int:
        """实时读配置：没传 settings、开关关闭、W=0 都返回 0（=旧行为）。"""
        settings = self.settings
        if settings is None or not bool(getattr(settings, "memory_chain_enabled", False)):
            return 0
        try:
            return max(0, min(3, int(getattr(settings, "read_width_coefficient", 0))))
        except (TypeError, ValueError):
            return 0

    def _expand_chain(
        self, anchors: list[RetrievedItem], *, budget: int
    ) -> tuple[list[RetrievedItem], dict[str, Any]]:
        """沿时间链/内容链扩散 W 层，最多 `max_inject_packets` 个包。"""
        width = self._chain_width()
        try:
            hard_limit = int(getattr(self.settings, "max_inject_packets", 6))
        except (TypeError, ValueError):
            hard_limit = 6
        hard_limit = max(len(anchors), min(12, hard_limit))

        seen = {item.id for item in anchors}
        frontier = [item.id for item in anchors]
        added: list[RetrievedItem] = []
        for _depth in range(width):
            if len(seen) >= hard_limit or not frontier:
                break
            next_frontier: list[int] = []
            for row in self._neighbour_rows(frontier):
                row_id = int(row["id"])
                if row_id in seen:
                    continue
                item = _episode_item(row)
                cost = item.estimated_tokens()
                if cost > budget:
                    continue
                seen.add(row_id)
                added.append(item)
                next_frontier.append(row_id)
                budget -= cost
                if len(seen) >= hard_limit:
                    break
            frontier = next_frontier

        ordered = [*anchors, *sorted(added, key=lambda item: item.importance, reverse=True)]
        return ordered, {
            "width": width,
            "anchors": len(anchors),
            "added": len(added),
            "limit": hard_limit,
        }

    def _neighbour_rows(self, frontier: list[int], *, per_anchor: int = 3) -> list[Any]:
        """取这些锚点的时间邻居 + 内容邻居（同分区、未归档），按重要度排序。"""
        placeholders = ",".join("?" * len(frontier))
        rows = self.store.db.query(
            "SELECT time_prev_id, time_next_id, content_link_ids FROM episodes"
            f" WHERE world_id = ? AND id IN ({placeholders})",
            (self.store.world_id, *frontier),
        )
        neighbours: set[int] = set()
        for row in rows:
            for key in ("time_prev_id", "time_next_id"):
                if row[key] is not None:
                    neighbours.add(int(row[key]))
            try:
                linked = json.loads(row["content_link_ids"] or "[]")
            except (TypeError, ValueError):
                linked = []
            for item in linked if isinstance(linked, list) else []:
                try:
                    neighbours.add(int(item))
                except (TypeError, ValueError):
                    continue
        neighbours -= set(frontier)
        if not neighbours:
            return []

        ids = sorted(neighbours)
        id_holders = ",".join("?" * len(ids))
        return self.store.db.query(
            f"SELECT {self._EPISODE_COLUMNS} FROM episodes"
            f" WHERE world_id = ? AND archived = 0 AND id IN ({id_holders})"
            " ORDER BY importance DESC, created_at DESC LIMIT ?",
            (self.store.world_id, *ids, per_anchor * max(1, len(frontier))),
        )

    # ------------------------------------------------------------------ 语义分
    async def _embed_query(self, query: str) -> np.ndarray | None:
        if self.embedder is None or not query:
            return None
        cached = self._query_cache.get(query)
        if cached is not None:
            return cached
        try:
            vectors = await self.embedder([query])
        except Exception:
            log.warning("查询向量化失败，本轮退化为词法+重要度检索", exc_info=True)
            return None
        if not vectors or not vectors[0]:
            return None
        vector = np.asarray(vectors[0], dtype=np.float32)
        if len(self._query_cache) > 256:
            self._query_cache.clear()
        self._query_cache[query] = vector
        return vector

    # -------------------------------------------------------------------- 打分
    def _score_all(
        self, pool: list[RetrievedItem], weights: dict[str, float], *, relevant: bool = False, browsing: bool = False
    ) -> list[RetrievedItem]:
        if not pool:
            return []
        now = datetime.now()
        for item in pool:
            recency = math.exp(-_age_days(item.created_at, now) / _RECENCY_HALFLIFE_DAYS)
            history = min(1.0, math.log1p(item.hit_count) / math.log1p(_HIT_SATURATION))
            item.components["recency"] = recency
            item.components["history"] = history
            item.components["importance"] = item.importance
            protected = item.pinned or item.source == "main_arc_milestone"
            bonus = _PINNED_BOOST if browsing else .015
            if relevant:
                item.score = (0.72 * item.components.get("semantic", 0.0)
                              + 0.24 * item.components.get("lexical", 0.0)
                              + 0.025 * item.importance + 0.045 * recency
                              + (0.015 if protected else 0))
                continue
            item.score = (
                weights.get("semantic", 0.0) * item.components.get("semantic", 0.0)
                + weights.get("lexical", 0.0) * item.components.get("lexical", 0.0)
                + weights.get("importance", 0.0) * item.importance
                + weights.get("recency", 0.0) * recency
                + weights.get("history", 0.0) * history * recency * min(1.0, item.components.get("lexical", 0.0))
                + (bonus if protected else 0.0)
            )
        return sorted(pool, key=lambda entry: entry.score, reverse=True)

    @staticmethod
    def _take(items: list[RetrievedItem], limit: int, budget_tokens: int) -> list[RetrievedItem]:
        chosen: list[RetrievedItem] = []
        used = 0
        for item in items:
            if len(chosen) >= limit:
                break
            cost = item.estimated_tokens()
            if used + cost > budget_tokens:
                continue
            chosen.append(item)
            used += cost
        return chosen


# --------------------------------------------------------------------- helpers


def _renormalize(weights: dict[str, float], *, drop: str) -> dict[str, float]:
    """去掉某一项后，把剩余权重按比例放大到总和为 1。"""
    remaining = {key: value for key, value in weights.items() if key != drop and value > 0}
    total = sum(remaining.values())
    if total <= 0:
        return {"importance": 1.0}
    return {key: value / total for key, value in remaining.items()}


def _age_days(iso: str, now: datetime) -> float:
    try:
        then = datetime.fromisoformat(iso)
    except (TypeError, ValueError):
        return 365.0
    # 库里的时间混着三种写法：`T` 分隔、空格分隔、以及带 `+08:00` / `Z` 的 UTC。
    # naive 与 aware 直接相减会抛 `TypeError: can't subtract offset-naive and
    # offset-aware datetimes`，而检索层把它吞成空结果——表现是「整轮记忆全没了」。
    # 统一换算成带时区的再比。
    if then.tzinfo is None:
        then = then.astimezone()
    if now.tzinfo is None:
        now = now.astimezone()
    return max(0.0, (now - then).total_seconds() / 86400.0)


def _tags(raw: str | None) -> list[str]:
    try:
        value = json.loads(raw or "[]")
    except ValueError:
        return []
    return [str(item) for item in value] if isinstance(value, list) else []


def _common(row: Any) -> dict[str, Any]:
    return {
        "id": int(row["id"]),
        "importance": float(row["importance"]),
        "created_at": row["created_at"],
        "hit_count": int(row["hit_count"]),
        "pinned": bool(row["pinned"]),
        "tags": _tags(row["tags_json"]),
        "source": row["source"],
    }


def _fact_item(row: Any) -> RetrievedItem:
    return RetrievedItem(
        kind="fact",
        day=row["event_day"],
        text=row["text"],
        source_episode_id=row["source_episode_id"],
        **_common(row),
    )


def _episode_item(row: Any) -> RetrievedItem:
    parts = [row["title"], row["summary"]]
    if row["user_state"]:
        parts.append(f"（他当时：{row['user_state']}）")
    text = " ".join(part for part in parts if part)
    return RetrievedItem(kind="episode", text=text, day=row["day"], time_of_day=row["time_of_day"], **_common(row))
