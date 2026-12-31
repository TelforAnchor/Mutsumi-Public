"""主动消息：决策闸门、生活推进、沉默出口与去重。"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta
from pathlib import Path
from typing import Any

import pytest

from app.config import Settings
from app.core.clock import Clock
from app.core.ratelimit import Cooldown
from app.llm.client import ChatResult
from app.memory.stack import MemoryStack
from app.proactive import silence
from app.proactive.planner import COOLDOWN_NAME, ProactivePlanner
from app.proactive.topics import ACTIVITIES, LifeSimulator, hour_weight
from app.qq.sender import Recipient

# ------------------------------------------------------------------- 沉默出口


class TestPassSentinel:
    def test_detects_pass(self) -> None:
        assert silence.parse_pass("[PASS]")
        assert silence.parse_pass("[PASS]\n")
        assert silence.parse_pass("  [PASS] 因为没什么可说")

    def test_ignores_normal_text(self) -> None:
        assert not silence.parse_pass("嗯。")
        assert not silence.parse_pass('{"text":"嗯。"}')
        assert not silence.parse_pass("")


class TestSimilarity:
    def test_identical(self) -> None:
        assert silence.similarity("今天下雨了", "今天下雨了") == 1.0

    def test_related(self) -> None:
        assert silence.similarity("今天下雨了，琴挪进屋里", "今天下雨了，我把琴挪进去了") > 0.4

    def test_unrelated(self) -> None:
        assert silence.similarity("今天下雨了", "明天要交报告") < 0.1

    def test_empty(self) -> None:
        assert silence.similarity("", "今天下雨了") == 0.0


class TestDuplicate:
    @pytest.mark.parametrize("text", ["嗯。", "……", "[原消息时间 2026-11-05T16:07:30]\n嗯。"])
    def test_exact_short_reply_and_timestamp_echo(self, text: str) -> None:
        previous = "……" if text == "……" else "嗯。"
        assert silence.is_duplicate(text, [previous])[0]

    def test_catches_repeat(self) -> None:
        recent = ["下雨了，我把琴挪进屋里了"]
        duplicate, hit = silence.is_duplicate("下雨了，我把琴挪进屋里了", recent)
        assert duplicate
        assert hit == recent[0]

    def test_detects_near_repeat(self) -> None:
        duplicate, _ = silence.is_duplicate("今天过得怎么样", ["今天过得怎么样呀"])
        assert duplicate

    def test_allows_new_content(self) -> None:
        duplicate, _ = silence.is_duplicate("院子里的黄瓜长高了一截", ["今天过得怎么样"])
        assert not duplicate

    def test_empty_text_is_duplicate(self) -> None:
        duplicate, _ = silence.is_duplicate("", ["x"])
        assert duplicate


class TestLooksEmpty:
    def test_catches_cliches(self) -> None:
        for text in ("在干嘛", "在干嘛呢", "今天过得怎么样", "吃饭了吗", "在吗"):
            assert silence.looks_empty(text), text

    def test_allows_substantive(self) -> None:
        for text in ("院子里的黄瓜长高了一截", "我把琴挪进屋里了", "嗯。"):
            assert not silence.looks_empty(text), text


class TestEvaluate:
    def test_allows_good_message(self) -> None:
        verdict = silence.evaluate(
            "院子里的黄瓜长高了一截",
            recent_texts=[],
            minutes_since_user=300,
            consecutive_unanswered=0,
        )
        assert verdict.allow

    def test_blocks_duplicate(self) -> None:
        verdict = silence.evaluate(
            "院子里的黄瓜长高了一截",
            recent_texts=["院子里的黄瓜长高了一截"],
            minutes_since_user=300,
            consecutive_unanswered=0,
        )
        assert verdict.blocked
        assert "太像" in verdict.reason

    def test_blocks_after_two_unanswered(self) -> None:
        verdict = silence.evaluate(
            "院子里的黄瓜长高了一截",
            recent_texts=[],
            minutes_since_user=300,
            consecutive_unanswered=2,
        )
        assert verdict.blocked

    def test_blocks_too_soon_after_user(self) -> None:
        verdict = silence.evaluate(
            "院子里的黄瓜长高了一截",
            recent_texts=[],
            minutes_since_user=2,
            consecutive_unanswered=0,
        )
        assert verdict.blocked
        assert "刚说完" in verdict.reason

    def test_blocks_cliche_when_recently_talked(self) -> None:
        verdict = silence.evaluate(
            "在干嘛",
            recent_texts=[],
            minutes_since_user=30,
            consecutive_unanswered=0,
        )
        assert verdict.blocked

    def test_allows_cliche_after_long_silence(self) -> None:
        verdict = silence.evaluate(
            "在干嘛",
            recent_texts=[],
            minutes_since_user=600,
            consecutive_unanswered=0,
        )
        assert verdict.allow

    def test_blocks_empty_text(self) -> None:
        verdict = silence.evaluate("", recent_texts=[], minutes_since_user=300, consecutive_unanswered=0)
        assert verdict.blocked


# -------------------------------------------------------------------- 生活模拟


class TestHourWeight:
    def test_deep_night_is_zero(self) -> None:
        for hour in (0, 1, 3, 6):
            assert hour_weight(hour) == 0.0, hour

    def test_evening_is_peak(self) -> None:
        assert hour_weight(21) == 1.0
        assert hour_weight(19) > hour_weight(10)

    def test_monotonic_table(self) -> None:
        assert hour_weight(12) > hour_weight(9)

    def test_early_morning_is_waking_up(self) -> None:
        assert 0 < hour_weight(7) < hour_weight(17)


class TestLifeSimulator:
    def test_picks_activity_on_first_advance(self, memory: MemoryStack) -> None:
        simulator = LifeSimulator(memory.state, memory.clock)
        activity = simulator.advance()
        assert activity in {item.text for item in ACTIVITIES} | {"已经睡了"}

    def test_sleep_window_forces_sleeping(self, memory: MemoryStack) -> None:
        # 直接把时钟钉在凌晨 3 点
        frozen = datetime.now().replace(hour=3, minute=0, second=0, microsecond=0)
        memory.clock.now = lambda: frozen  # type: ignore[method-assign]
        simulator = LifeSimulator(memory.state, memory.clock)

        assert simulator.advance() == "已经睡了"
        assert memory.state.get().activity == "已经睡了"

    def test_waking_up_replaces_sleep(self, memory: MemoryStack) -> None:
        awake = memory.clock.now().replace(hour=10, minute=0)
        memory.clock.now = lambda: awake
        memory.state.set_activity("已经睡了")
        simulator = LifeSimulator(memory.state, memory.clock)
        activity = simulator.advance()
        assert activity != "已经睡了"

    def test_does_not_change_before_interval(self, memory: MemoryStack) -> None:
        simulator = LifeSimulator(memory.state, memory.clock)
        first = simulator.advance(force=True)
        # 门槛是随机 45~150 分钟，刚换完不该再换
        assert simulator.advance() == first

    def test_force_changes(self, memory: MemoryStack) -> None:
        simulator = LifeSimulator(memory.state, memory.clock)
        simulator.advance(force=True)
        # 有概率抽到同一个，所以只断言"强行推进不报错，且结果落库了"
        changed = simulator.advance(force=True)
        assert changed
        assert memory.state.get().activity == changed

    def test_context_line_mentions_period(self, memory: MemoryStack) -> None:
        simulator = LifeSimulator(memory.state, memory.clock)
        simulator.advance(force=True)
        line = simulator.context_line()
        assert "/" in line
        assert len(line) > 3


# -------------------------------------------------- 状态会不会「合理切换」
#
# 这一组盯的是「她的日子有没有真的在过」。之前有两个真问题：
#   · 清晨（05:00–07:00）**一项活动都排不上**，池子空了就退化成抽全部活动。
#     默认睡眠时段 00:30–07:30 恰好盖住了这个空档所以没暴露——但用户一改作息，
#     她就会在早上六点「上课」。
#   · 心情的「回归基线」挂在每日保养上（每天一次），而曲线是按小时设计的，
#     结果 factor 直接饱和、一步跳回基线；而且它拿被 patch 顶掉的 updated_at
#     反推时间，经常什么都不做。心情实际是一条冻住的直线。


class TestActivityPoolCoverage:
    def test_every_period_has_candidates(self) -> None:
        """每个时段都得有活动可选，否则会退化成不合理的选择。"""
        periods = ("清晨", "早晨", "上午", "中午", "下午", "傍晚", "晚上", "深夜")
        from app.proactive.topics import _PERIOD_POOL

        empty = [period for period in periods if not _PERIOD_POOL.get(period)]
        assert empty == [], f"这些时段没有可选活动: {empty}"

    def test_period_table_matches_the_catalogue(self) -> None:
        """时段表里的每个活动都得在目录里，目录里的每个活动也都得排进某个时段。

        两边对不上是静默失效：写错一个字 → 那个活动永远抽不到，
        而 `ACTIVITIES` 摊平之后看起来一切正常。
        """
        from app.proactive.topics import _CATALOGUE_BY_TEXT, _PERIOD_POOL

        in_table = {text for texts in _PERIOD_POOL.values() for text in texts}
        assert in_table - set(_CATALOGUE_BY_TEXT) == set(), "时段表里有目录中没有的活动"
        assert set(_CATALOGUE_BY_TEXT) - in_table == set(), "有些活动排不进任何时段，永远抽不到"

    def test_empty_pool_falls_back_to_idle_not_everything(
        self, memory: MemoryStack, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """池子空的时候宁可发呆，也不能去抽「上课」这种明显不合时宜的。"""
        from app.proactive import topics

        simulator = LifeSimulator(memory.state, memory.clock)
        moment = memory.clock.moment()
        # 把当前时段的活动池清空
        monkeypatch.setitem(topics._PERIOD_POOL, moment.period, ())
        picked = simulator._pick(moment, mood=0.0)  # noqa: SLF001
        assert picked.text == "发呆"

    def test_night_never_picks_a_class(self, memory: MemoryStack) -> None:
        """深夜只该有睡觉、躺着、洗澡这一类。"""
        frozen = datetime.now().replace(hour=2, minute=0, second=0, microsecond=0)
        memory.clock.now = lambda: frozen  # type: ignore[method-assign]
        simulator = LifeSimulator(memory.state, memory.clock)
        picks = {simulator._pick(memory.clock.moment(), mood=0.0).text for _ in range(60)}  # noqa: SLF001
        assert "上课" not in picks
        assert "在图书馆" not in picks

    def test_mood_shifts_what_she_picks(self, memory: MemoryStack) -> None:
        """心情参与抽取：低落时更容易躺着/发呆，心情好时更容易出门或练琴。"""
        import random

        random.seed(20261021)
        from collections import Counter

        frozen = datetime.now().replace(hour=20, minute=0, second=0, microsecond=0)
        memory.clock.now = lambda: frozen  # type: ignore[method-assign]
        simulator = LifeSimulator(memory.state, memory.clock)
        moment = memory.clock.moment()

        def sample(mood: float) -> Counter:
            return Counter(simulator._pick(moment, mood=mood).text for _ in range(400))  # noqa: SLF001

        low = sample(-80.0)
        high = sample(80.0)

        # 「躺着」在低落时明显更容易，「散步」在心情好时明显更容易
        assert low["躺着"] > high["躺着"], f"低落 {low['躺着']} vs 高涨 {high['躺着']}"
        assert high["散步"] > low["散步"], f"高涨 {high['散步']} vs 低落 {low['散步']}"

    def test_mood_never_makes_an_activity_impossible(self, memory: MemoryStack) -> None:
        """心情只是倾向，不是门槛 —— 极端心情下每件事都还有机会。"""
        frozen = datetime.now().replace(hour=20, minute=0, second=0, microsecond=0)
        memory.clock.now = lambda: frozen  # type: ignore[method-assign]
        simulator = LifeSimulator(memory.state, memory.clock)
        moment = memory.clock.moment()

        seen = {
            simulator._pick(moment, mood=-100.0).text  # noqa: SLF001
            for _ in range(600)
        }
        assert "散步" in seen, "心情到底了也总该有一次想出门"

    def test_hints_are_available_without_picking(self) -> None:
        """线索表要在导入时就铺满。

        以前只有被抽中过才写入，于是进程重启后 `hint_for()` 对从数据库恢复出来的
        活动一无所知——主动消息里就少一句「手上有土」这种线索。
        """
        from app.proactive.topics import LifeSimulator as Sim

        assert Sim.hint_for("练琴") == "刚从琴上抬起头"
        assert Sim.hint_for("在院子里") == "手上有土"
        assert Sim.hint_for("已经睡了") == ""


class TestHourlyCadence:
    """「正在做的事」每小时换一次。

    原来是 45~150 分钟随机间隔，结果是：10:59 换过一次，11:00 又换一次（一小时内两回），
    而且换的时刻天天漂移、谁都预期不到。改成按整点判断。
    """

    def _due(self, memory: MemoryStack, hours_ago: float) -> bool:
        simulator = LifeSimulator(memory.state, memory.clock)
        stamp = datetime.now() - timedelta(hours=hours_ago)
        return simulator._is_due(stamp.isoformat())  # noqa: SLF001

    def test_same_hour_is_not_due(self, memory: MemoryStack) -> None:
        assert self._due(memory, 0.0) is False

    def test_crossing_an_hour_is_due(self, memory: MemoryStack) -> None:
        assert self._due(memory, 1.0) is True

    def test_empty_timestamp_is_due(self, memory: MemoryStack) -> None:
        simulator = LifeSimulator(memory.state, memory.clock)
        assert simulator._is_due("") is True  # noqa: SLF001

    def test_broken_timestamp_is_due(self, memory: MemoryStack) -> None:
        simulator = LifeSimulator(memory.state, memory.clock)
        assert simulator._is_due("不是时间") is True  # noqa: SLF001

    def test_activity_carries_a_mood_factor(self) -> None:
        from app.proactive.topics import Activity

        outgoing = Activity("散步", 4, low=0.6, high=1.4)
        assert outgoing.mood_factor(-100) == pytest.approx(0.6)
        assert outgoing.mood_factor(100) == pytest.approx(1.4)
        assert outgoing.mood_factor(0) == pytest.approx(1.0)

    def test_neutral_activity_ignores_mood(self) -> None:
        from app.proactive.topics import Activity

        school = Activity("上课", 7)  # low/high 都是 1：该去就得去
        assert school.mood_factor(-100) == pytest.approx(1.0)
        assert school.mood_factor(100) == pytest.approx(1.0)


class TestMoodDrift:
    def test_half_hour_step_is_partial_not_a_snap(self, memory: MemoryStack) -> None:
        """半小时只走一小步——这是这次修复的核心。

        旧实现一天只跑一次，factor = min(1, 0.15×24) = 1，一步就跳回基线。
        """
        memory.state.patch(mood=60.0, mood_baseline=0.0)
        simulator = LifeSimulator(memory.state, memory.clock)

        delta = simulator.drift_mood(hours=0.5)
        after = memory.state.get().mood

        assert delta < 0
        assert 50 < after < 60, f"半小时应该只走一小步，实际 {after}"
        # 不能一步到底
        assert after != 0.0

    def test_keeps_converging_over_many_steps(self, memory: MemoryStack) -> None:
        """连续走很多步才会靠近基线，而不是一次跳完。"""
        memory.state.patch(mood=60.0, mood_baseline=0.0)
        simulator = LifeSimulator(memory.state, memory.clock)
        for _ in range(24):  # 12 小时
            simulator.drift_mood(hours=0.5)
        assert memory.state.get().mood < 15

    def test_no_drift_when_already_at_baseline(self, memory: MemoryStack) -> None:
        memory.state.patch(mood=0.0, mood_baseline=0.0)
        simulator = LifeSimulator(memory.state, memory.clock)
        assert simulator.drift_mood(hours=0.5) == 0.0

    def test_drift_mirrors_to_other_partitions(self, memory: MemoryStack) -> None:
        """她只有一个人：A 那边心情降了，B 那边不能还是原样。"""
        from app.memory.state import StateStore

        other = StateStore(memory.db, "other_world")
        other.patch(mood=0.0, mood_baseline=0.0)
        memory.state.patch(mood=60.0, mood_baseline=0.0)

        simulator = LifeSimulator(memory.state, memory.clock)
        simulator.drift_mood(hours=0.5, mirror_states=(other,))

        assert other.get().mood == memory.state.get().mood

    def test_drift_ignores_broken_partition(self, memory: MemoryStack) -> None:
        """某个分区写不进去，不能把整轮推进带崩。"""

        class _Broken:
            def patch(self, **fields: Any) -> None:
                raise RuntimeError("数据库挂了")

        memory.state.patch(mood=60.0, mood_baseline=0.0)
        simulator = LifeSimulator(memory.state, memory.clock)
        delta = simulator.drift_mood(hours=0.5, mirror_states=(_Broken(),))  # type: ignore[arg-type]
        assert delta < 0  # 主分区照常推进

    def test_activity_change_no_longer_resets_the_mood_clock(self, memory: MemoryStack) -> None:
        """换活动不该影响心情推进。

        旧实现拿 `state.updated_at` 反推经过时间，而换活动会写这个字段，
        于是「刚换过活动」= 心情不衰减。现在步长是调用方给的，与它无关。
        """
        memory.state.patch(mood=60.0, mood_baseline=0.0)
        simulator = LifeSimulator(memory.state, memory.clock)

        simulator.advance(force=True)  # 写 updated_at
        delta = simulator.drift_mood(hours=0.5)

        assert delta < 0, "换了活动之后心情照样该往基线走"


# -------------------------------------------------------------------- 决策


@dataclass
class FakeModels:
    script: list[str] = field(default_factory=list)
    calls: list[list[dict[str, Any]]] = field(default_factory=list)

    def is_available(self, name: str) -> bool:
        return True

    async def chat(self, name: str, messages: list[dict[str, Any]], **kwargs: Any) -> ChatResult:
        self.calls.append(messages)
        text = self.script.pop(0) if self.script else "[PASS]"
        return ChatResult(text=text, model="fake", prompt_tokens=10, completion_tokens=5)


@dataclass
class FakeSender:
    sent: list[tuple[str, str]] = field(default_factory=list)
    allow: bool = True
    delay: float = 0.0

    async def send_text(self, recipient: Recipient, text: str, **kwargs: Any) -> bool:
        if self.delay:
            # 让出事件循环，模拟真实的网络往返——并发用例需要这个空隙
            await asyncio.sleep(self.delay)
        if not self.allow:
            return False
        self.sent.append((recipient.conversation_id, text))
        return True


@pytest.fixture
def memory(tmp_path: Path) -> MemoryStack:
    """带假模型的最小记忆栈。"""
    from app.memory.stack import build as build_memory

    settings = Settings(_env_file=None, data_dir=tmp_path, log_level="WARNING")  # type: ignore[arg-type]
    settings.life_schedule_enabled = False
    models = FakeModels()
    clock = Clock(settings.timezone, time(0, 30), time(7, 30))
    stack = build_memory(settings=settings, clock=clock, models=models)  # type: ignore[arg-type]
    try:
        yield stack
    finally:
        stack.db.close()


def _settings(tmp_path: Path, **overrides: Any) -> Settings:
    # 本文件验证保留的旧模式；新版主链由 test_contact_chain 单独验收。
    overrides.setdefault("companion_enabled", False)
    return Settings(_env_file=None, data_dir=tmp_path, log_level="WARNING", **overrides)  # type: ignore[arg-type]


def _planner(
    memory: MemoryStack,
    tmp_path: Path,
    sender: FakeSender | None = None,
    persona: Any = None,
    **overrides: Any,
) -> tuple[ProactivePlanner, FakeSender]:
    settings = _settings(tmp_path, **overrides)
    fake_sender = sender or FakeSender()
    planner = ProactivePlanner(
        settings=settings,
        clock=memory.clock,
        memory=memory,
        sender=fake_sender,  # type: ignore[arg-type]
        cooldown=Cooldown(),
        persona=persona,
    )
    return planner, fake_sender


# 把时钟钉在傍晚 19 点：权重最高，最容易触达"可以开口"。
# 必须是 aware datetime —— 生产代码里 Clock 返回的就是带时区的，
# 用 naive 会掩盖掉真实的类型错误。
from zoneinfo import ZoneInfo  # noqa: E402

_TZ = ZoneInfo("Asia/Shanghai")
_EVENING = datetime.now(_TZ).replace(hour=19, minute=0, second=0, microsecond=0)


def _freeze_evening(memory: MemoryStack) -> None:
    memory.clock.now = lambda: _EVENING  # type: ignore[method-assign]
    memory.clock.period_of = lambda dt: "晚上"  # type: ignore[method-assign]


class TestPlannerGates:
    def test_disabled_switch(self, memory: MemoryStack, tmp_path: Path) -> None:
        planner, _ = _planner(memory, tmp_path, proactive_enabled=False)
        decision = planner.evaluate("private:1", None)
        assert not decision.should
        assert "关闭" in decision.reason

    def test_sleep_window_blocks(self, memory: MemoryStack, tmp_path: Path) -> None:
        memory.clock.now = lambda: _EVENING.replace(hour=3)  # type: ignore[method-assign]
        planner, _ = _planner(memory, tmp_path)
        decision = planner.evaluate("private:1", None)
        assert not decision.should
        assert "睡眠" in decision.reason

    def test_daily_max_blocks(self, memory: MemoryStack, tmp_path: Path) -> None:
        _freeze_evening(memory)
        for _ in range(3):
            memory.store.log_proactive(trigger="t", intent="i", decision="sent", text="x")
        planner, _ = _planner(memory, tmp_path, proactive_daily_max=3)
        decision = planner.evaluate("private:1", None)
        assert not decision.should
        assert "上限" in decision.reason

    def test_cooldown_blocks(self, memory: MemoryStack, tmp_path: Path) -> None:
        _freeze_evening(memory)
        planner, _ = _planner(memory, tmp_path)
        planner.cooldown.touch(COOLDOWN_NAME, 600)
        decision = planner.evaluate("private:1", None)
        assert not decision.should
        assert "冷却" in decision.reason

    def test_unanswered_blocks(self, memory: MemoryStack, tmp_path: Path) -> None:
        _freeze_evening(memory)
        # 判定看的是**会话历史里她的主动发言**，不是 proactive_log
        for _ in range(2):
            memory.record_message("private:1", "assistant", "在忙吗", is_proactive=True)
        planner, _ = _planner(memory, tmp_path)
        decision = planner.evaluate("private:1", None)
        assert not decision.should
        assert decision.reason.startswith("[PASS]")
        assert "没被回应" in decision.reason

    def test_recent_user_message_blocks(self, memory: MemoryStack, tmp_path: Path) -> None:
        _freeze_evening(memory)
        planner, _ = _planner(memory, tmp_path)
        decision = planner.evaluate("private:1", _EVENING - timedelta(minutes=2))
        assert not decision.should
        assert "才说过话" in decision.reason

    def test_eventually_allows_over_many_ticks(self, memory: MemoryStack, tmp_path: Path) -> None:
        _freeze_evening(memory)
        planner, _ = _planner(memory, tmp_path)
        last_user = _EVENING - timedelta(hours=5)

        # 概率型决策，跑多次总该放行一次
        allowed = any(planner.evaluate("private:1", last_user).should for _ in range(200))
        assert allowed

    def test_probability_is_not_always_one(self, memory: MemoryStack, tmp_path: Path) -> None:
        _freeze_evening(memory)
        planner, _ = _planner(memory, tmp_path)
        last_user = _EVENING - timedelta(minutes=60)
        results = [planner.evaluate("private:1", last_user).should for _ in range(200)]
        assert any(results) and not all(results)

    def test_intent_chosen_by_idle_time(self, memory: MemoryStack, tmp_path: Path) -> None:
        planner, _ = _planner(memory, tmp_path)
        assert planner._pick_intent(None)[0] == "久未联系"  # noqa: SLF001
        assert planner._pick_intent(600)[0] == "近期记忆"  # noqa: SLF001
        assert planner._pick_intent(30)[0] == "生活状态"  # noqa: SLF001


class TestPlannerPrompt:
    def test_prompt_has_all_required_sections(self, memory: MemoryStack, tmp_path: Path) -> None:
        from app.memory.retrieval import RetrievalResult

        _freeze_evening(memory)
        planner, _ = _planner(memory, tmp_path)
        decision = planner.evaluate("private:1", _EVENING - timedelta(hours=6))
        decision.should = True
        decision.intent = "近期记忆"

        prompt = planner.build_prompt(decision, RetrievalResult(), "晚上 / 练琴")
        for fragment in (
            "【主动对话】",
            "主动意图：",
            "发言对象：",
            "当前生活状态：",
            "当前状态栏：",
            "当前打扰判断：",
            "证据边界：",
            "当前说话人格：若叶睦",
            "沉默出口：",
            "emotion 设为 silent",
            "绝对不要问「在干嘛」",
        ):
            assert fragment in prompt, fragment

    def test_prompt_includes_pinned_memory(self, memory: MemoryStack, tmp_path: Path) -> None:
        from app.memory.retrieval import RetrievalResult

        memory.store.add_pinned("约定", "每天说晚安")
        _freeze_evening(memory)
        planner, _ = _planner(memory, tmp_path)
        decision = planner.evaluate("private:1", None)
        decision.should = True

        recalled = RetrievalResult(pinned=memory.store.pinned())
        prompt = planner.build_prompt(decision, recalled, "晚上 / 练琴")
        assert "每天说晚安" in prompt


class TestPlannerRun:
    async def test_reported_three_message_sequence_does_not_repeat(
        self, memory: MemoryStack, tmp_path: Path,
    ) -> None:
        _freeze_evening(memory)
        text = "（把视线从手机屏幕移开，轻轻合上手里那本英语书）……知道了。"
        memory.record_message("private:1", "assistant", text)
        planner, sender = _planner(memory, tmp_path)
        planner.evaluate = lambda *args, **kwargs: _allow()  # type: ignore[method-assign]
        models = memory.consolidator.models
        models.script = [text, "[原消息时间 2026-11-05T16:07:30]\n" + text]  # type: ignore[attr-defined]

        first = await planner.run_once(conversation_id="private:1", last_user_at=None, send=True)
        for _ in range(12):
            memory.store.log_proactive(trigger="t", intent="i", decision="blocked", note="冷却中")
        second = await planner.run_once(conversation_id="private:1", last_user_at=None, send=True)

        assert not first.sent and not second.sent and not sender.sent
        assert len(memory.store.recent_messages("private:1")) == 1
        assert len(models.calls) == 2  # type: ignore[attr-defined]
        assert "历史对话已结束" in models.calls[0][-1]["content"]  # type: ignore[attr-defined]

    @pytest.mark.parametrize("as_json", [True, False])
    async def test_does_not_replay_normal_chat_reply(
        self, memory: MemoryStack, tmp_path: Path, as_json: bool,
    ) -> None:
        import json

        _freeze_evening(memory)
        text = "（把视线从手机屏幕移开，轻轻合上手里那本英语书）……知道了。"
        memory.record_message("private:1", "assistant", text)
        before = len(memory.store.recent_messages("private:1"))
        planner, sender = _planner(memory, tmp_path)
        planner.evaluate = lambda *args, **kwargs: _allow()  # type: ignore[method-assign]
        memory.consolidator.models.script = [json.dumps({"text": text}) if as_json else text]  # type: ignore[attr-defined]

        outcome = await planner.run_once(conversation_id="private:1", last_user_at=None, send=True)

        assert not outcome.sent
        assert "太像" in outcome.blocked_reason
        assert not sender.sent
        assert planner.stats["spoke"] == 0
        assert planner.cooldown.remaining_seconds(COOLDOWN_NAME) == 0
        assert len(memory.store.recent_messages("private:1")) == before
        assert memory.store.proactive_sent_today(memory.clock.day_start_epoch()) == 0

    async def test_blocked_checks_do_not_hide_last_sent_message(
        self, memory: MemoryStack, tmp_path: Path,
    ) -> None:
        _freeze_evening(memory)
        text = "我把琴挪进屋里了。"
        memory.store.log_proactive(trigger="t", intent="i", decision="sent", text=text)
        for _ in range(15):
            memory.store.log_proactive(trigger="t", intent="i", decision="blocked", note="冷却中")
        planner, sender = _planner(memory, tmp_path)
        planner.evaluate = lambda *args, **kwargs: _allow()  # type: ignore[method-assign]
        memory.consolidator.models.script = [text]  # type: ignore[attr-defined]

        outcome = await planner.run_once(conversation_id="private:1", last_user_at=None, send=True)

        assert not outcome.sent and "太像" in outcome.blocked_reason
        assert not sender.sent

    @pytest.mark.parametrize("as_json", [True, False])
    async def test_history_timestamp_is_never_sent(
        self, memory: MemoryStack, tmp_path: Path, as_json: bool,
    ) -> None:
        import json

        _freeze_evening(memory)
        text = "[原消息时间 2026-11-05T16:07:30]\n窗边的黄瓜长高了一点。"
        planner, sender = _planner(memory, tmp_path)
        planner.evaluate = lambda *args, **kwargs: _allow()  # type: ignore[method-assign]
        memory.consolidator.models.script = [json.dumps({"text": text}) if as_json else text]  # type: ignore[attr-defined]

        outcome = await planner.run_once(conversation_id="private:1", last_user_at=None, send=True)

        assert not outcome.sent and "时间标记" in outcome.blocked_reason
        assert not sender.sent

    async def test_replay_of_single_delivered_bubble_is_blocked(
        self, memory: MemoryStack, tmp_path: Path,
    ) -> None:
        _freeze_evening(memory)
        text = "……给你。"
        memory.record_message("private:1", "assistant", "（把黄瓜切成薄片，放在小盘子里）切好了。\n" + text)
        planner, sender = _planner(memory, tmp_path)
        planner.evaluate = lambda *args, **kwargs: _allow()  # type: ignore[method-assign]
        memory.consolidator.models.script = [text]  # type: ignore[attr-defined]

        outcome = await planner.run_once(conversation_id="private:1", last_user_at=None, send=True)

        assert not outcome.sent and not sender.sent

    async def test_new_content_not_blocked_by_user_other_conversation_or_failed_candidate(
        self, memory: MemoryStack, tmp_path: Path,
    ) -> None:
        _freeze_evening(memory)
        text = "院子里的黄瓜长高了一截。"
        memory.record_message("private:1", "user", text)
        memory.record_message("private:2", "assistant", text)
        memory.for_world("other").record_message("private:1", "assistant", text)
        memory.store.log_proactive(trigger="t", intent="i", decision="pass", text=text)
        planner, sender = _planner(memory, tmp_path)
        planner.evaluate = lambda *args, **kwargs: _allow()  # type: ignore[method-assign]
        memory.consolidator.models.script = [text]  # type: ignore[attr-defined]

        outcome = await planner.run_once(conversation_id="private:1", last_user_at=None, send=True)

        assert outcome.sent and sender.sent == [("private:1", text)]

    async def test_model_pass_is_respected(self, memory: MemoryStack, tmp_path: Path) -> None:
        _freeze_evening(memory)
        planner, sender = _planner(memory, tmp_path)

        outcome = await planner.run_once(conversation_id="private:1", last_user_at=_EVENING - timedelta(hours=6), send=True)
        # 默认脚本回 [PASS]，或者在决策阶段就被概率拦下
        assert not outcome.sent
        assert sender.sent == []

    async def test_sends_when_model_speaks(self, memory: MemoryStack, tmp_path: Path) -> None:
        _freeze_evening(memory)
        planner, sender = _planner(memory, tmp_path)
        presentation = []
        planner.on_reply = lambda reply, conversation, world, text: presentation.append((reply.emotion, conversation, world, text))
        models = memory.consolidator.models
        models.script = ['{"text":"院子里的黄瓜长高了一截。","emotion":"calm"}']  # type: ignore[attr-defined]

        # 把概率闸门拿掉，专测发送路径
        planner.evaluate = lambda conversation_id, last_user_at, **_: _allow()  # type: ignore[method-assign]
        outcome = await planner.run_once(conversation_id="private:1", last_user_at=_EVENING - timedelta(hours=6), send=True)

        assert outcome.sent
        assert presentation == [('calm', 'private:1', memory.world_id, outcome.text)]
        assert sender.sent == [("private:1", "院子里的黄瓜长高了一截。")]
        assert planner.stats["spoke"] == 1

    async def test_sets_cooldown_after_speaking(self, memory: MemoryStack, tmp_path: Path) -> None:
        _freeze_evening(memory)
        planner, _ = _planner(memory, tmp_path, proactive_cooldown_min=90)
        memory.consolidator.models.script = ['{"text":"院子里的黄瓜长高了一截。"}']  # type: ignore[attr-defined]

        planner.evaluate = lambda conversation_id, last_user_at, **_: _allow()  # type: ignore[method-assign]
        await planner.run_once(conversation_id="private:1", last_user_at=None, send=True)

        assert planner.cooldown.remaining_seconds(COOLDOWN_NAME) > 0

    async def test_records_her_line_into_history(self, memory: MemoryStack, tmp_path: Path) -> None:
        _freeze_evening(memory)
        planner, _ = _planner(memory, tmp_path)
        memory.consolidator.models.script = ['{"text":"院子里的黄瓜长高了一截。"}']  # type: ignore[attr-defined]

        planner.evaluate = lambda conversation_id, last_user_at, **_: _allow()  # type: ignore[method-assign]
        await planner.run_once(conversation_id="private:1", last_user_at=None, send=True)

        messages = memory.store.recent_messages("private:1")
        assert messages and messages[-1].content == "院子里的黄瓜长高了一截。"

    async def test_blocks_repeat_of_previous_line(self, memory: MemoryStack, tmp_path: Path) -> None:
        _freeze_evening(memory)
        planner, sender = _planner(memory, tmp_path)
        memory.store.log_proactive(
            trigger="t", intent="i", decision="sent", text="院子里的黄瓜长高了一截"
        )
        memory.consolidator.models.script = ['{"text":"院子里的黄瓜长高了一截。"}']  # type: ignore[attr-defined]

        planner.evaluate = lambda conversation_id, last_user_at, **_: _allow()  # type: ignore[method-assign]
        outcome = await planner.run_once(conversation_id="private:1", last_user_at=None, send=True)

        assert not outcome.sent
        assert "太像" in outcome.blocked_reason
        assert sender.sent == []

    async def test_dry_run_does_not_send(self, memory: MemoryStack, tmp_path: Path) -> None:
        _freeze_evening(memory)
        planner, sender = _planner(memory, tmp_path)
        memory.consolidator.models.script = ['{"text":"院子里的黄瓜长高了一截。"}']  # type: ignore[attr-defined]

        planner.evaluate = lambda conversation_id, last_user_at, **_: _allow()  # type: ignore[method-assign]
        outcome = await planner.run_once(conversation_id="private:1", last_user_at=None, send=False)

        assert outcome.text
        assert not outcome.sent
        assert sender.sent == []

    async def test_model_error_is_contained(self, memory: MemoryStack, tmp_path: Path) -> None:
        _freeze_evening(memory)
        planner, _ = _planner(memory, tmp_path)

        async def boom(*args: Any, **kwargs: Any) -> ChatResult:
            raise RuntimeError("上游 500")

        memory.consolidator.models.chat = boom  # type: ignore[method-assign]
        planner.evaluate = lambda conversation_id, last_user_at, **_: _allow()  # type: ignore[method-assign]

        outcome = await planner.run_once(conversation_id="private:1", last_user_at=None, send=True)
        assert not outcome.sent
        assert "上游 500" in outcome.blocked_reason
        assert planner.stats["errors"] == 1


def _allow():
    from app.proactive.planner import Decision

    return Decision(True, "测试放行", trigger="生活状态", intent="随手分享一下此刻在做什么")


class TestProactiveStreak:
    """「她主动发满 2 条就必须等玩家先开口，回她的搭话不算重新开口」。

    这是用户 2026-10-16 定的规则，**取代**了原来基于
    `proactive_log.replied_within_min` 的统计 —— 那套会被 `mark_answered()`
    整批清零（`LIMIT 3`），导致闭嘴判定永远不成立。
    """

    def test_counts_her_proactive_messages(self, memory: MemoryStack) -> None:
        memory.record_message("private:1", "assistant", "在忙吗", is_proactive=True)
        assert memory.store.proactive_streak("private:1") == 1

    def test_two_proactive_messages_reach_the_limit(self, memory: MemoryStack) -> None:
        for _ in range(2):
            memory.record_message("private:1", "assistant", "在忙吗", is_proactive=True)
        assert memory.store.proactive_streak("private:1") == 2

    def test_normal_assistant_replies_do_not_count(self, memory: MemoryStack) -> None:
        memory.record_message("private:1", "assistant", "嗯。", is_proactive=False)
        assert memory.store.proactive_streak("private:1") == 0

    def test_replying_to_her_proactive_message_does_not_clear(self, memory: MemoryStack) -> None:
        """核心：回她的主动搭话**不算**重新开口，计数必须保留。"""
        memory.record_message("private:1", "assistant", "在忙吗", is_proactive=True)
        memory.record_message("private:1", "assistant", "黄瓜长好了", is_proactive=True)
        memory.record_message("private:1", "user", "刚看到")

        assert memory.store.proactive_streak("private:1") == 2, "回复不该清零"

    def test_user_opening_in_normal_conversation_clears(self, memory: MemoryStack) -> None:
        memory.record_message("private:1", "assistant", "在忙吗", is_proactive=True)
        # 她在正常对话里回了一句（非主动），随后玩家说话 —— 这才叫「玩家先开口」
        memory.record_message("private:1", "assistant", "嗯。", is_proactive=False)
        memory.record_message("private:1", "user", "我回来了")

        assert memory.store.proactive_streak("private:1") == 0

    def test_cleared_streak_lets_her_speak_again(self, memory: MemoryStack, tmp_path: Path) -> None:
        _freeze_evening(memory)
        for _ in range(2):
            memory.record_message("private:1", "assistant", "在忙吗", is_proactive=True)
        memory.record_message("private:1", "assistant", "嗯。", is_proactive=False)
        memory.record_message("private:1", "user", "我回来了")

        planner, _ = _planner(memory, tmp_path)
        assert memory.store.proactive_streak("private:1") == 0
        # 计数清掉之后不再因「没被回应」被拦（概率仍是随机的，所以跑多次）
        assert any(not planner.evaluate("private:1", None).reason.startswith("连着") for _ in range(20))

    def test_mark_answered_no_longer_drives_the_guard(
        self, memory: MemoryStack, tmp_path: Path
    ) -> None:
        """记录在案的旧行为：`mark_answered()` 会把统计整批清零，
        正因如此它不能再当判据。这条用例锁住"新判据不看它"。"""
        _freeze_evening(memory)
        planner, _ = _planner(memory, tmp_path)
        for _ in range(2):
            memory.record_message("private:1", "assistant", "在忙吗", is_proactive=True)
        memory.store.log_proactive(trigger="t", intent="i", decision="sent", text="在忙吗")

        assert memory.store.consecutive_unanswered_proactive() == 1
        planner.mark_answered("private:1")
        # 旧指标被清零了……
        assert memory.store.consecutive_unanswered_proactive() == 0
        # ……但新的判据不受影响，她依然闭嘴
        assert memory.store.proactive_streak("private:1") == 2
        assert not planner.evaluate("private:1", None).should


class TestDailyWindow:
    """「今天发了几条」必须按配置时区的日界切，不能按 UTC。"""

    def test_day_start_is_local_midnight(self, memory: MemoryStack) -> None:
        now = datetime(2026, 10, 17, 10, 0, tzinfo=_TZ)
        expected = datetime(2026, 10, 17, 0, 0, tzinfo=_TZ).timestamp()
        assert memory.clock.day_start_epoch(now) == expected

    def test_counts_only_today_in_local_time(self, memory: MemoryStack, tmp_path: Path) -> None:
        """本地今日 01:00 算今天，本地昨日 23:00 不算。

        旧实现拿 `epoch - epoch % 86400` 当日界，那是 UTC 0 点 —— 在东八区等于
        本地 08:00。于是本地 01:00 发的那条会被算成「昨天」，凌晨的额度凭空多出来。
        """
        now = datetime(2026, 10, 17, 10, 0, tzinfo=_TZ)
        memory.clock.now = lambda: now  # type: ignore[method-assign]

        today_0100 = datetime(2026, 10, 17, 1, 0, tzinfo=_TZ).timestamp()
        yesterday_2300 = datetime(2026, 10, 16, 23, 0, tzinfo=_TZ).timestamp()
        for epoch in (today_0100, yesterday_2300):
            memory.db.execute(
                "INSERT INTO proactive_log(world_id, iso, epoch, trigger, intent, decision, text)"
                " VALUES(?,?,?,?,?,?,?)",
                (memory.world_id, "2026-10-16T00:00:00", epoch, "t", "i", "sent", "x"),
            )

        assert memory.store.proactive_sent_today(memory.clock.day_start_epoch()) == 1

    def test_daily_cap_frees_up_after_local_midnight(
        self, memory: MemoryStack, tmp_path: Path
    ) -> None:
        """昨天用满了额度，过了本地 0 点要重新可用（哪怕 UTC 还在同一天）。"""
        memory.clock.now = lambda: datetime(2026, 10, 17, 10, 0, tzinfo=_TZ)  # type: ignore[method-assign]
        memory.clock.period_of = lambda dt: "上午"  # type: ignore[method-assign]
        planner, _ = _planner(memory, tmp_path, proactive_daily_max=1)

        yesterday = datetime(2026, 10, 16, 20, 0, tzinfo=_TZ).timestamp()
        memory.db.execute(
            "INSERT INTO proactive_log(world_id, iso, epoch, trigger, intent, decision, text)"
            " VALUES(?,?,?,?,?,?,?)",
            (memory.world_id, "2026-10-16T20:00:00", yesterday, "t", "i", "sent", "x"),
        )
        reason = planner.evaluate("private:1", None).reason
        assert "上限" not in reason


class TestWorldIsolation:
    def test_for_world_rejects_empty(self, memory: MemoryStack) -> None:
        """空分区名必须报错，不能静默退回默认分区。

        漏传一个 world_id 就变成「读写别人的记忆」，而且不报错、不写日志——
        这种坏数据最难查，所以宁可在入口直接炸。
        """
        with pytest.raises(ValueError, match="world_id"):
            memory.for_world("")

    def test_for_world_returns_default_for_itself(self, memory: MemoryStack) -> None:
        assert memory.for_world(memory.world_id) is memory


class TestRecallPartition:
    """Use the target store, but never let stored labels manufacture a query."""

    async def test_recall_query_uses_target_partition(
        self, memory: MemoryStack, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from app.llm.client import ChatResult
        from app.memory.retrieval import RetrievalResult

        other = memory.for_world("w_other")
        other.state.get()  # 建出这一行
        memory.db.execute("UPDATE state SET keywords = '琴房 黄瓜' WHERE world_id = 'w_other'")
        memory.db.execute("UPDATE state SET keywords = '' WHERE world_id = 'default'")

        captured: dict[str, str] = {}

        async def fake_recall(query: str, *, budget_tokens: int = 1600, track_usage: bool = True) -> RetrievalResult:
            assert not track_usage  # 预演不能影响真实使用计数
            captured["query"] = query
            return RetrievalResult()

        async def fake_chat(*args: Any, **kwargs: Any) -> ChatResult:
            return ChatResult(text="[PASS]", model="fake", prompt_tokens=1, completion_tokens=1)

        monkeypatch.setattr(other, "recall", fake_recall)
        async def wrong_store(*args, **kwargs):
            captured["wrong_store"] = "called"
            return RetrievalResult()

        monkeypatch.setattr(memory, "recall", wrong_store)
        monkeypatch.setattr(other.consolidator.models, "chat", fake_chat)
        monkeypatch.setattr(memory.consolidator.models, "chat", fake_chat)
        monkeypatch.setattr("random.random", lambda: 0.0)  # 让概率闸门放行

        _freeze_evening(memory)
        planner, _ = _planner(memory, tmp_path)
        await planner.run_once(conversation_id="private:9", last_user_at=None, send=False, stack=other)

        assert "wrong_store" not in captured
        assert "琴房" not in captured["query"]


class TestProactiveGuard:
    """主动消息也是她说的话：要带人设，也要过出口守卫。"""

    def _persona(self, tmp_path: Path) -> Any:
        from app.persona.loader import PersonaLoader

        directory = tmp_path / "persona"
        directory.mkdir()
        (directory / "mutsumi.md").write_text("你是若叶睦，话很少。", encoding="utf-8")
        return PersonaLoader(directory)

    def test_prompt_contains_persona(self, memory: MemoryStack, tmp_path: Path) -> None:
        from app.memory.retrieval import RetrievalResult
        from app.proactive.planner import Decision

        planner, _ = _planner(memory, tmp_path, persona=self._persona(tmp_path))
        prompt = planner.build_prompt(Decision(True, intent="久未联系"), RetrievalResult(), "在练琴")
        assert "你是若叶睦" in prompt

    async def test_ai_self_disclosure_is_not_sent(
        self, memory: MemoryStack, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _freeze_evening(memory)
        monkeypatch.setattr("random.random", lambda: 0.0)
        memory.consolidator.models.script = ['{"text":"作为一个AI，我无法回答。"}']
        planner, sender = _planner(memory, tmp_path, persona=self._persona(tmp_path))

        outcome = await planner.run_once(conversation_id="private:1", last_user_at=None, send=True)

        assert sender.sent == []
        assert not outcome.sent
        assert outcome.blocked_reason

    async def test_json_without_text_is_not_sent_verbatim(
        self, memory: MemoryStack, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """模型只给 inner_thought 时，绝不能把整段 JSON 当正文发出去。"""
        _freeze_evening(memory)
        monkeypatch.setattr("random.random", lambda: 0.0)
        memory.consolidator.models.script = ['{"inner_thought":"想他了","text":""}']
        planner, sender = _planner(memory, tmp_path, persona=self._persona(tmp_path))

        outcome = await planner.run_once(conversation_id="private:1", last_user_at=None, send=True)

        # 主动消息可不打扰；重试仍为空不机械补问候，更不能发送内部JSON。
        assert not outcome.text.startswith("{")
        assert not sender.sent
        assert "没有可发送正文" in outcome.blocked_reason


class TestSnapshot:
    async def test_snapshot_fields(self, memory: MemoryStack, tmp_path: Path) -> None:
        _freeze_evening(memory)
        planner, _ = _planner(memory, tmp_path, proactive_daily_max=5)
        snapshot = planner.snapshot()
        assert snapshot["enabled"] is True
        assert snapshot["dailyMax"] == 5
        assert "sentToday" in snapshot
        assert "unanswered" in snapshot
        assert "hourWeight" in snapshot


class TestRecipientParsing:
    def test_private(self) -> None:
        recipient = Recipient.from_conversation_id("private:123")
        assert recipient.user_id == 123
        assert recipient.group_id is None
        assert recipient.conversation_id == "private:123"

    def test_group(self) -> None:
        recipient = Recipient.from_conversation_id("group:456")
        assert recipient.group_id == 456
        assert recipient.is_group
        assert recipient.conversation_id == "group:456"

    def test_invalid(self) -> None:
        with pytest.raises(ValueError):
            Recipient.from_conversation_id("private:abc")


class TestConcurrentSends:
    """检定与发送必须串行。

    定时任务与后台「立即发送」可以同时进来：两边都读到「今天还没发满」，
    然后各发一条——用户定的「发满 2 条就闭嘴」「每天 N 条」就被绕过去了。
    """

    async def test_concurrent_run_once_respects_daily_limit(
        self, memory: MemoryStack, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import asyncio

        _freeze_evening(memory)
        monkeypatch.setattr("random.random", lambda: 0.0)
        # 今天已经发过 1 条，上限 2 → 只该再发 1 条
        memory.store.log_proactive(trigger="t", intent="i", decision="sent", text="早先发的")
        memory.consolidator.models.script = ['{"text":"第一条"}', '{"text":"第二条"}']

        from app.memory.retrieval import RetrievalResult

        async def fake_recall(query: str, *, budget_tokens: int = 1600) -> RetrievalResult:
            return RetrievalResult()

        monkeypatch.setattr(memory, "recall", fake_recall)

        sender = FakeSender(delay=0.02)
        planner, _ = _planner(
            memory, tmp_path, sender=sender, proactive_daily_max=2, proactive_cooldown_min=0
        )

        await asyncio.gather(
            planner.run_once(conversation_id="private:1", last_user_at=None, send=True),
            planner.run_once(conversation_id="private:1", last_user_at=None, send=True),
        )

        assert len(sender.sent) == 1


class TestIdleThreshold:
    """用户定的节奏：每 20 分钟检定一次，但**45 分钟没说话**才允许开口。

    早先门槛是 8 分钟：他刚聊完十分钟，她就又开口了。
    """

    def test_thirty_minutes_is_too_soon(self, memory: MemoryStack, tmp_path: Path) -> None:
        _freeze_evening(memory)
        planner, _ = _planner(memory, tmp_path)
        last_user_at = memory.clock.now() - timedelta(minutes=30)

        decision = planner.evaluate("private:1", last_user_at)

        assert not decision.should
        assert "45" in decision.reason

    def test_sixty_minutes_is_allowed(self, memory: MemoryStack, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        _freeze_evening(memory)
        monkeypatch.setattr("random.random", lambda: 0.0)
        planner, _ = _planner(memory, tmp_path)
        last_user_at = memory.clock.now() - timedelta(minutes=60)

        decision = planner.evaluate("private:1", last_user_at)

        assert decision.should, decision.reason

    def test_threshold_comes_from_settings(
        self, memory: MemoryStack, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """门槛是配置项，不是代码常量——后台改完立刻按新值判定。"""
        _freeze_evening(memory)
        monkeypatch.setattr("random.random", lambda: 0.0)
        planner, _ = _planner(memory, tmp_path, proactive_idle_minutes=10)

        decision = planner.evaluate("private:1", memory.clock.now() - timedelta(minutes=30))

        assert decision.should, decision.reason

    def test_silence_gate_uses_the_same_threshold(self) -> None:
        """出口闸门不能还留着 8 分钟那份拷贝。"""
        from app.proactive import silence

        blocked = silence.evaluate(
            "院子里的黄瓜长高了一截", recent_texts=[], minutes_since_user=30, consecutive_unanswered=0
        )
        assert blocked.blocked

        allowed = silence.evaluate(
            "院子里的黄瓜长高了一截", recent_texts=[], minutes_since_user=60, consecutive_unanswered=0
        )
        assert allowed.allow, allowed.reason

        # 门槛可配置：调到 10 分钟后，30 分钟前的对话不再拦
        custom = silence.evaluate(
            "院子里的黄瓜长高了一截",
            recent_texts=[],
            minutes_since_user=30,
            consecutive_unanswered=0,
            idle_enough_min=10,
        )
        assert custom.allow, custom.reason


class TestKeyInfo:
    def test_key_info_combines_contact_state_and_claims(self, memory: MemoryStack) -> None:
        """「关于他」= 联系人名字 + 备注 + 分区状态 + 已确认画像里的城市/年龄。"""
        memory.profile.upsert_claim(category="stable", slot_key="城市", text="他住在北京")
        memory.profile.upsert_claim(category="stable", slot_key="年龄", text="25 岁")

        block = memory.key_info(name="小林", kind="private", note="语言学，爱吃黄瓜")

        assert block.startswith("【关于他】")
        assert "- 名字：小林" in block
        assert "- 备注：语言学，爱吃黄瓜" in block
        assert "- 关系：" in block
        assert "- 城市：他住在北京" in block
        assert "- 年龄：25 岁" in block

    def test_key_info_survives_broken_state(self, memory: MemoryStack) -> None:
        """拼装失败只返回空串，绝不能让整轮回复挂掉。"""
        import app.memory.keyinfo as keyinfo

        original = keyinfo.render_key_info

        def boom(**_kwargs):
            raise RuntimeError("炸了")

        memory.key_info.__globals__["render_key_info"] = boom
        try:
            assert memory.key_info(name="小林") == ""
        finally:
            memory.key_info.__globals__["render_key_info"] = original


class TestLifeProgressInPrompt:
    def test_prompt_includes_specific_progress(
        self, memory: MemoryStack, tmp_path: Path
    ) -> None:
        from app.life.threads import LifeEvent
        from app.memory.retrieval import RetrievalResult
        from app.proactive.planner import Decision

        planner, _ = _planner(memory, tmp_path)
        prompt = planner.build_prompt(
            Decision(True, "测试"),
            RetrievalResult(),
            "在阳台",
            stack=memory,
            life_events=[
                LifeEvent(id=1, thread_id=1, at="", kind="advance",
                          note="阳台的黄瓜：从「播种」到「发芽」", shared=False)
            ],
        )

        assert "从「播种」到「发芽」" in prompt
        assert "不要编" in prompt

    def test_prompt_says_when_there_is_nothing_to_share(
        self, memory: MemoryStack, tmp_path: Path
    ) -> None:
        from app.memory.retrieval import RetrievalResult
        from app.proactive.planner import Decision

        planner, _ = _planner(memory, tmp_path)
        prompt = planner.build_prompt(
            Decision(True, "测试"), RetrievalResult(), "在阳台", stack=memory, life_events=[]
        )

        assert "没有近期未分享的角色事件" in prompt


class TestLifeBlock:
    def test_life_block_lists_threads(self, memory: MemoryStack) -> None:
        from app.life.threads import ensure_defaults

        ensure_defaults(memory.db)
        assert "阳台的黄瓜" not in memory.life_block()
        memory.settings.life_autonomous_outcomes = False
        block = memory.life_block()

        assert "【你最近在忙】" in block
        assert "阳台的黄瓜" in block


class TestScheduledDecision:
    def test_scheduled_bypasses_idle_and_quota(self, memory: MemoryStack, tmp_path: Path) -> None:
        _freeze_evening(memory)
        planner, _ = _planner(memory, tmp_path, proactive_daily_max=0)

        decision = planner.evaluate(
            "private:1", planner.clock.now(), scheduled=True
        )

        assert decision.should is True
        assert decision.trigger == "定时会话"


class TestScheduledQuota:
    def test_scheduled_messages_do_not_consume_quota(self, memory: MemoryStack) -> None:
        memory.store.log_proactive(
            trigger="定时会话", intent="定时", decision="sent", text="到点了"
        )
        memory.store.log_proactive(
            trigger="久未联系", intent="日常", decision="sent", text="在吗"
        )

        assert memory.store.proactive_sent_today(0) == 1
