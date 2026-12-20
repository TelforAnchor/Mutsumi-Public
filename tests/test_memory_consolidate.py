"""归纳：把对话压成情景 / 事实 / 画像断言。"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from app.core.clock import Clock
from app.llm.client import ChatResult
from app.memory.consolidate import Consolidator, _clamp, _extract_json
from app.memory.profile import ProfileStore
from app.memory.state import StateStore
from app.memory.store import MemoryStore

# --------------------------------------------------------------------- 测试替身


@dataclass
class FakeModels:
    script: list[str] = field(default_factory=list)
    calls: list[list[dict[str, Any]]] = field(default_factory=list)
    available: bool = True

    def is_available(self, name: str) -> bool:
        return self.available and name == "summarize"

    async def chat(self, name: str, messages: list[dict[str, Any]], **kwargs: Any) -> ChatResult:
        self.calls.append(messages)
        text = self.script.pop(0) if self.script else "{}"
        return ChatResult(text=text, model="fake-summarize", prompt_tokens=50, completion_tokens=30)


CONSOLIDATION_JSON = json.dumps(
    {
        "episode": {
            "title": "聊了冬天和实习",
            "summary": "他说要准备入冬了，下周三要交实习报告。",
            "userState": "有点累，睡得很晚",
            "mutsumiState": "在院子里看黄瓜",
            "emotion": "平静",
            "importance": 0.65,
            "tags": ["季节", "实习", "日常"],
        },
        "facts": [
            {"text": "玩家说他下周三要交实习报告", "importance": 0.8, "tags": ["实习"]},
            {"text": "玩家说他最近睡得晚", "importance": 0.5, "tags": ["作息"]},
        ],
        "claims": [
            {
                "category": "recent",
                "slotKey": "实习安排",
                "text": "他下周三要交实习报告",
                "evidenceQuote": "下周三要交实习报告",
                "explicit": True,
            },
            {
                "category": "habit",
                "slotKey": "作息",
                "text": "他睡得比较晚",
                "evidenceQuote": "最近老是很晚才睡",
                "explicit": False,
            },
        ],
    },
    ensure_ascii=False,
)


def _clock() -> Clock:
    from datetime import time

    return Clock("Asia/Shanghai", time(0, 30), time(7, 30))


def _consolidator(
    store: MemoryStore,
    profile: ProfileStore,
    state: StateStore,
    script: list[str],
    *,
    min_messages: int = 1,
) -> tuple[Consolidator, FakeModels]:
    models = FakeModels(script=script)
    consolidator = Consolidator(
        store=store,
        profile=profile,
        state=state,
        models=models,  # type: ignore[arg-type]
        clock=_clock(),
        messages_per_batch=30,
        min_messages=min_messages,
    )
    return consolidator, models


def _seed(store: MemoryStore, count: int = 6) -> None:
    for index in range(count):
        text = {0: "下周三要交实习报告", 1: "开了，比我想的早两天",
                2: "最近老是很晚才睡"}.get(index, f"第{index}句话")
        store.add_message("private:1", "user" if index % 2 == 0 else "assistant", text)


# ------------------------------------------------------------------------ 用例


class TestExtractJson:
    def test_plain(self) -> None:
        assert _extract_json('{"a": 1}') == {"a": 1}

    def test_fenced(self) -> None:
        assert _extract_json('```json\n{"a": 1}\n```') == {"a": 1}

    def test_with_surrounding_text(self) -> None:
        assert _extract_json('好的：\n{"a": 1}\n完毕') == {"a": 1}

    def test_nested_braces(self) -> None:
        assert _extract_json('{"a": {"b": [1,2]}}') == {"a": {"b": [1, 2]}}

    def test_braces_inside_string(self) -> None:
        assert _extract_json('{"a": "这里的 { 不算"}') == {"a": "这里的 { 不算"}

    def test_missing_raises(self) -> None:
        with pytest.raises(ValueError):
            _extract_json("没有 json")

    def test_truncated_raises(self) -> None:
        with pytest.raises(ValueError):
            _extract_json('{"a": 1')


class TestClamp:
    def test_bounds(self) -> None:
        assert _clamp(1.5, 0.5) == 1.0
        assert _clamp(-1, 0.5) == 0.0
        assert _clamp("0.7", 0.5) == 0.7
        assert _clamp("不是数字", 0.5) == 0.5
        assert _clamp(None, 0.5) == 0.5


class TestConsolidation:
    async def test_full_cycle(
        self, store: MemoryStore, profile: ProfileStore, state: StateStore
    ) -> None:
        _seed(store)
        consolidator, models = _consolidator(store, profile, state, [CONSOLIDATION_JSON])

        report = await consolidator.consolidate_pending(force=True)
        assert report is not None
        assert report.ok
        assert report.episode_id > 0
        assert report.facts_new == 2
        assert report.claims_created == 2
        assert report.candidates == 1  # 只有非 explicit 的那条进候选池
        assert report.messages_consumed == 6
        assert len(models.calls) == 1

    async def test_retry_does_not_duplicate_episode(
        self, store: MemoryStore, profile: ProfileStore, state: StateStore
    ) -> None:
        """归纳失败重跑不能多出一条一模一样的记忆。

        `_persist` 是「写 episode + 写 facts + 写 claims + 标记已归纳」四步，
        中途失败时消息不会被标记，调度器下次还会重跑；而 episodes 没有唯一键。
        使用同一来源批次，重试结果不受模型标题是否变化影响。
        """
        _seed(store)
        consolidator, _ = _consolidator(
            store, profile, state, [CONSOLIDATION_JSON, CONSOLIDATION_JSON]
        )
        first = await consolidator.consolidate_pending(force=True)
        assert first is not None

        # 模拟重新排队同一来源批次；不制造另一批新消息冒充重试。
        store.db.execute("UPDATE messages SET consolidated=0")
        second = await consolidator.consolidate_pending(force=True)
        assert second is not None

        episodes = store.recent_episodes(limit=10)
        assert [episode.title for episode in episodes] == ["聊了冬天和实习"]
        assert second.episode_id == first.episode_id

    async def test_episode_content_stored(
        self, store: MemoryStore, profile: ProfileStore, state: StateStore
    ) -> None:
        _seed(store)
        consolidator, _ = _consolidator(store, profile, state, [CONSOLIDATION_JSON])
        report = await consolidator.consolidate_pending(force=True)
        assert report is not None

        episode = store.get_episode(report.episode_id)
        assert episode is not None
        assert episode.title == "聊了冬天和实习"
        assert episode.tags == ["季节", "实习", "日常"]
        assert episode.importance == pytest.approx(0.65)
        assert "入冬" in episode.summary

    async def test_facts_searchable_afterwards(
        self, store: MemoryStore, profile: ProfileStore, state: StateStore
    ) -> None:
        _seed(store)
        consolidator, _ = _consolidator(store, profile, state, [CONSOLIDATION_JSON])
        await consolidator.consolidate_pending(force=True)
        hits = store.search("实习报告")
        assert len(hits) == 1

    async def test_explicit_claim_confirmed_compressed_is_candidate(
        self, store: MemoryStore, profile: ProfileStore, state: StateStore
    ) -> None:
        _seed(store)
        consolidator, _ = _consolidator(store, profile, state, [CONSOLIDATION_JSON])
        await consolidator.consolidate_pending(force=True)

        confirmed = profile.claims(status="confirmed")
        candidates = profile.claims(status="candidate")
        assert any(claim.slot_key == "实习安排" for claim in confirmed)
        assert any(claim.slot_key == "作息" for claim in candidates)

    async def test_evidence_quotes_are_recorded(
        self, store: MemoryStore, profile: ProfileStore, state: StateStore
    ) -> None:
        _seed(store)
        consolidator, _ = _consolidator(store, profile, state, [CONSOLIDATION_JSON])
        await consolidator.consolidate_pending(force=True)

        claim = next(c for c in profile.claims() if c.slot_key == "实习安排")
        ledger = profile.evidence_for(claim.claim_id)
        assert ledger[0].evidence_quote == "下周三要交实习报告"

    async def test_messages_marked_consolidated(
        self, store: MemoryStore, profile: ProfileStore, state: StateStore
    ) -> None:
        _seed(store)
        consolidator, _ = _consolidator(store, profile, state, [CONSOLIDATION_JSON])
        await consolidator.consolidate_pending(force=True)
        assert store.unconsolidated_messages() == []

        # 再跑一次不该重复归纳
        assert await consolidator.consolidate_pending(force=True) is None

    async def test_revision_bumped(
        self, store: MemoryStore, profile: ProfileStore, state: StateStore
    ) -> None:
        _seed(store)
        before = store.db.revision()
        consolidator, _ = _consolidator(store, profile, state, [CONSOLIDATION_JSON])
        await consolidator.consolidate_pending(force=True)
        assert store.db.revision() > before


class TestThresholds:
    async def test_skips_when_below_minimum(
        self, store: MemoryStore, profile: ProfileStore, state: StateStore
    ) -> None:
        _seed(store, count=3)
        consolidator, models = _consolidator(store, profile, state, [CONSOLIDATION_JSON], min_messages=8)
        assert await consolidator.consolidate_pending() is None
        assert models.calls == []

    async def test_force_overrides_minimum(
        self, store: MemoryStore, profile: ProfileStore, state: StateStore
    ) -> None:
        _seed(store, count=3)
        consolidator, _ = _consolidator(store, profile, state, [CONSOLIDATION_JSON], min_messages=8)
        report = await consolidator.consolidate_pending(force=True)
        assert report is not None and report.ok

    async def test_no_messages_returns_none(
        self, store: MemoryStore, profile: ProfileStore, state: StateStore
    ) -> None:
        consolidator, _ = _consolidator(store, profile, state, [CONSOLIDATION_JSON])
        assert await consolidator.consolidate_pending(force=True) is None

    async def test_unconfigured_slot_returns_none(
        self, store: MemoryStore, profile: ProfileStore, state: StateStore
    ) -> None:
        _seed(store)
        consolidator, models = _consolidator(store, profile, state, [CONSOLIDATION_JSON])
        models.available = False
        assert await consolidator.consolidate_pending(force=True) is None


class TestFailureHandling:
    async def test_model_error_reports_and_keeps_messages(
        self, store: MemoryStore, profile: ProfileStore, state: StateStore
    ) -> None:
        _seed(store)

        class Broken(FakeModels):
            async def chat(self, name: str, messages: list[dict[str, Any]], **kwargs: Any) -> ChatResult:
                raise RuntimeError("上游 503")

        models = Broken()
        consolidator = Consolidator(
            store=store,
            profile=profile,
            state=state,
            models=models,  # type: ignore[arg-type]
            clock=_clock(),
            min_messages=1,
        )
        report = await consolidator.consolidate_pending(force=True)
        assert report is not None
        assert not report.ok
        assert "上游 503" in report.error
        # 消息必须保留，下次还能重试
        assert len(store.unconsolidated_messages()) == 6

    async def test_bad_json_reports_error(
        self, store: MemoryStore, profile: ProfileStore, state: StateStore
    ) -> None:
        _seed(store)
        consolidator, _ = _consolidator(store, profile, state, ["这不是 JSON"])
        report = await consolidator.consolidate_pending(force=True)
        assert report is not None
        assert not report.ok
        assert len(store.unconsolidated_messages()) == 6

    async def test_empty_payload_still_writes_episode(
        self, store: MemoryStore, profile: ProfileStore, state: StateStore
    ) -> None:
        _seed(store)
        consolidator, _ = _consolidator(store, profile, state, ['{"episode": {"title": "闲聊", "summary": "没什么"}}'])
        report = await consolidator.consolidate_pending(force=True)
        assert report is not None and report.ok
        assert report.facts_new == 0
        assert report.episode_id > 0


class TestTranscript:
    async def test_prompt_contains_transcript_and_boundary_rule(
        self, store: MemoryStore, profile: ProfileStore, state: StateStore
    ) -> None:
        store.add_message("private:1", "user", "今天好累")
        store.add_message("private:1", "assistant", "……嗯。")
        consolidator, models = _consolidator(store, profile, state, ["{}"])
        await consolidator.consolidate_pending(force=True)

        system = models.calls[0][0]["content"]
        user = models.calls[0][1]["content"]
        assert "证据边界" in system
        assert "禁止推断" in system
        assert "玩家：今天好累" in user
        assert "若叶睦：……嗯。" in user

    async def test_embedder_used_for_episode_and_facts(
        self, store: MemoryStore, profile: ProfileStore, state: StateStore
    ) -> None:
        _seed(store)
        calls: list[list[str]] = []

        async def embedder(texts: list[str]) -> list[list[float]]:
            calls.append(list(texts))
            return [[0.1] * 8 for _ in texts]

        models = FakeModels(script=[CONSOLIDATION_JSON])
        consolidator = Consolidator(
            store=store,
            profile=profile,
            state=state,
            models=models,  # type: ignore[arg-type]
            clock=_clock(),
            embedder=embedder,
            min_messages=1,
        )
        report = await consolidator.consolidate_pending(force=True)
        assert report is not None and report.ok
        # 情景 + 2 条事实，一次调用全部搞定
        assert len(calls) == 1
        assert len(calls[0]) == 3

        row = store.db.query_one("SELECT embedding FROM facts LIMIT 1")
        assert row is not None and row["embedding"] is not None


class TestBackfill:
    async def test_backfills_missing_vectors(
        self, store: MemoryStore, profile: ProfileStore, state: StateStore
    ) -> None:
        store.add_fact("事实甲")
        store.add_fact("事实乙")
        store.add_episode(day="2026-10-14", time_of_day="晚上", title="标题", summary="摘要")

        async def embedder(texts: list[str]) -> list[list[float]]:
            return [[0.5] * 4 for _ in texts]

        models = FakeModels()
        consolidator = Consolidator(
            store=store,
            profile=profile,
            state=state,
            models=models,  # type: ignore[arg-type]
            clock=_clock(),
            embedder=embedder,
        )
        filled = await consolidator.backfill_embeddings()
        assert filled == 3

        # 再跑一次没有可填的了
        assert await consolidator.backfill_embeddings() == 0

    async def test_no_embedder_is_noop(
        self, store: MemoryStore, profile: ProfileStore, state: StateStore
    ) -> None:
        store.add_fact("事实甲")
        consolidator, _ = _consolidator(store, profile, state, [])
        assert await consolidator.backfill_embeddings() == 0


class TestTimeContext:
    async def test_episode_gets_day_and_period(
        self, store: MemoryStore, profile: ProfileStore, state: StateStore
    ) -> None:
        store.add_message("private:1", "user", "晚安")
        consolidator, models = _consolidator(store, profile, state, [CONSOLIDATION_JSON])
        report = await consolidator.consolidate_pending(force=True)
        assert report is not None

        episode = store.get_episode(report.episode_id)
        assert episode is not None
        from datetime import datetime

        assert episode.day == datetime.now().strftime("%Y-%m-%d")
        assert episode.time_of_day  # 由打卡时间推出

        hint = models.calls[0][1]["content"]
        assert "这段对话发生在" in hint


_ = Path  # 保持导入一致性


class TestPacketArchive:
    async def test_persist_writes_packet_fields_and_archive(
        self, store: MemoryStore, profile: ProfileStore, state: StateStore
    ) -> None:
        """归纳要顺手写 packet：内心独白、五要素、原话、冷库指针、固定标记。"""
        payload = json.dumps(
            {
                "episode": {
                    "title": "黄瓜开花与约定",
                    "summary": "他问我黄瓜开花了没有，我说开了，比想的早两天。",
                    "userState": "晚上刚下班",
                    "mutsumiState": "在阳台浇水",
                    "emotion": "安静的高兴",
                    "importance": 0.9,
                    "tags": ["黄瓜", "约定"],
                    "thoughts": "想让他看看，又怕显得太当回事。",
                    "event_elements": {
                        "time": "2026-10-20 晚上",
                        "location": "阳台",
                        "people": ["玩家", "若叶睦"],
                        "keywords": ["黄瓜", "开花"],
                    },
                    "quotes": ["开了", "比我想的早两天"],
                    "unresolved": ["他说明天想看成片"],
                    "sensory": "泥土是湿的",
                    "auto_pin": True,
                },
                "facts": [],
                "claims": [],
            },
            ensure_ascii=False,
        )
        _seed(store, 7)
        store.add_message("private:1", "assistant", "嗯。", meta={
            "delivery_status": "confirmed", "character_impression": "想让他看看，又怕显得太当回事。",
        })
        reflection = json.dumps({"sources": [1]})
        consolidator, _models = _consolidator(store, profile, state, [payload, reflection])
        await consolidator.consolidate_pending(force=True)

        episode = store.recent_episodes(1)[0]
        assert episode.thoughts.startswith("想让他看看")
        assert episode.event_elements["location"] == "阳台"
        assert episode.location == "阳台"
        assert episode.quotes == ["开了", "比我想的早两天"]
        assert episode.unresolved == ["他说明天想看成片"]
        assert episode.sensory == "泥土是湿的"
        assert episode.pinned is True
        assert episode.raw_archive_ref.startswith("archives/")
        assert (store.db.path.parent / episode.raw_archive_ref).exists()

    async def test_auto_pin_requires_high_importance(
        self, store: MemoryStore, profile: ProfileStore, state: StateStore
    ) -> None:
        payload = json.dumps(
            {
                "episode": {
                    "title": "普通闲聊",
                    "summary": "随便聊了两句。",
                    "importance": 0.4,
                    "tags": [],
                    "auto_pin": True,
                },
                "facts": [],
                "claims": [],
            },
            ensure_ascii=False,
        )
        consolidator, _models = _consolidator(store, profile, state, [payload])
        _seed(store, 8)

        await consolidator.consolidate_pending(force=True)

        assert store.recent_episodes(1)[0].pinned is False


class TestLifeExtraction:
    async def test_thread_note_and_plan_are_persisted(
        self, store: MemoryStore, profile: ProfileStore, state: StateStore
    ) -> None:
        from datetime import datetime, timedelta

        future = (datetime.now() + timedelta(hours=3)).isoformat(timespec="seconds")
        payload = json.dumps(
            {
                "episode": {
                    "title": "学做饭与明天的安排",
                    "summary": "他说可以试试学做饭，我记下了。",
                    "importance": 0.6,
                    "tags": ["做饭"],
                },
                "facts": [],
                "claims": [],
                "life_threads": [{"title": "学做饭"}],
                "life_notes": ["今天第一次做了番茄炒蛋，盐放多了"],
                "schedule_modifications": [
                    {"at": future, "action": "查黄瓜追肥的方法", "location": "自己的房间"}
                ],
            },
            ensure_ascii=False,
        )
        consolidator, _models = _consolidator(store, profile, state, [payload])
        _seed(store, 8)

        await consolidator.consolidate_pending(force=True)

        thread = store.db.query_one("SELECT title, source FROM life_threads WHERE title = '学做饭'")
        assert thread is not None and thread["source"] == "conversation"
        notes = [row["note"] for row in store.db.query("SELECT note FROM life_events WHERE kind = 'note'")]
        assert any("盐放多了" in note for note in notes)
        plans = store.db.query("SELECT at, note FROM life_events WHERE kind = 'plan'")
        assert plans and "追肥" in plans[0]["note"]



    async def test_plans_are_persisted(
        self, store: MemoryStore, profile: ProfileStore, state: StateStore
    ) -> None:
        payload = json.dumps(
            {
                "episode": {"title": "他的计划", "summary": "他说这周要画完。", "importance": 0.6, "tags": []},
                "plans": [{"title": "这周画完设计稿", "steps": ["找参考", "上色"], "cadence_hours": 12}],
            },
            ensure_ascii=False,
        )
        consolidator, _models = _consolidator(store, profile, state, [payload])
        _seed(store, 8)

        await consolidator.consolidate_pending(force=True)

        row = store.db.query_one("SELECT title, steps_json, cadence_hours FROM plans")
        assert row is not None
        assert row["title"] == "这周画完设计稿"
        assert row["cadence_hours"] == 12
        assert "找参考" in row["steps_json"]

    async def test_invalid_plan_is_ignored(
        self, store: MemoryStore, profile: ProfileStore, state: StateStore
    ) -> None:
        payload = json.dumps(
            {
                "episode": {"title": "普通的一天", "summary": "聊了两句。", "importance": 0.3, "tags": []},
                "facts": [],
                "claims": [],
                "schedule_modifications": [{"at": "2020-01-01T10:00", "action": "过去的事"}],
            },
            ensure_ascii=False,
        )
        consolidator, _models = _consolidator(store, profile, state, [payload])
        _seed(store, 8)

        await consolidator.consolidate_pending(force=True)

        assert store.db.query("SELECT id FROM life_events WHERE kind = 'plan'") == []
