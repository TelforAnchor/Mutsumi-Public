"""主动消息规划器：决定「什么时候可以开口」。

决策链（任一条不通过就安静）：

    开关 → 睡眠时段 → 今日次数 → 冷却 → 未被回应的条数
         → 时段概率 → 素材是否够 → 生成 → 去重

刻意把「不该说话」的判据放在「说什么」之前——先把打扰拦掉，再想内容。
这样即使模型很爱说话，也不会变成烦人的推送。
"""

from __future__ import annotations

import asyncio
import json
import random
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime

from app.companion import rhythm
from app.config import Settings
from app.core.clock import Clock
from app.core.logging import get_logger, perspective
from app.core.ratelimit import Cooldown
from app.life.threads import LifeEvent, mark_shared_for_text, pending_shares, record_delivery
from app.llm.context import build_frame, role_context
from app.llm.guard import autofix, inspect
from app.llm.output import CharacterReply, _extract_json_object
from app.memory.experience import delivered_metadata
from app.memory.retrieval import RetrievalResult
from app.memory.stack import MemoryStack
from app.persona.loader import PersonaLoader
from app.proactive.contact import READING_INTRO, reading_material
from app.proactive.plan_context import asked_selected_plan, check_still_current, choose_check, reference
from app.proactive.silence import evaluate, parse_pass
from app.proactive.topics import LifeSimulator, hour_weight
from app.qq.sender import Recipient, Sender

log = get_logger("proactive.planner")

# 「他多久没说话才允许开口」放在 silence 里，和出口闸门共用同一个门槛。
# 用户 2026-10-19 定的节奏：每 20 分钟检定、45 分钟没说话才开口。
# 早先这里是 8 分钟，另一个闸门也各写一份 8——改一处永远漏一处。

COOLDOWN_NAME = "proactive"


@dataclass
class Decision:
    should: bool
    reason: str = ""
    trigger: str = ""
    intent: str = ""
    weight: float = 0.0

    def line(self) -> str:
        return f"{'开口' if self.should else '沉默'}｜{self.reason}"


@dataclass
class ProactiveOutcome:
    decision: Decision
    text: str = ""
    sent: bool = False
    blocked_reason: str = ""
    memory_summary: str = ""
    details: dict[str, object] = field(default_factory=dict)

    def supersede(self, reason):
        self.text = ""
        self.blocked_reason = reason or "场景或输入已变化，稍后重新判断"
        self.details = {"superseded": True, "retryable": True}
        return self


class ProactivePlanner:
    def __init__(
        self,
        *,
        settings: Settings,
        clock: Clock,
        memory: MemoryStack,
        sender: Sender,
        cooldown: Cooldown,
        persona: PersonaLoader | None = None,
        on_reply: Callable[[CharacterReply, str, str, str], None] | None = None,
    ) -> None:
        self.settings = settings
        self.clock = clock
        self.memory = memory
        self.sender = sender
        self.cooldown = cooldown
        # 主动消息也是她说的，必须带同一份人设。
        # 早先这里只有一句「当前说话人格：若叶睦」，等于让模型裸奔着开口——
        # 生成质量全看运气，出了 OOC 也没有出口闸门拦。
        self.persona = persona
        self.on_reply = on_reply
        # 检定 → 生成 → 发送 → 记账必须串行，否则并发时会绕过「今天几条」的判定。
        self._lock = asyncio.Lock()
        self.life = LifeSimulator(memory.state, clock)
        self.stats = {"evaluated": 0, "spoke": 0, "passed": 0, "blocked": 0, "errors": 0}
        self.last: ProactiveOutcome | None = None

    def uses_contact_chain(self, stack: MemoryStack | None = None) -> bool:
        from app.memory.db import Database

        return bool(getattr(self.settings, "companion_enabled", False)) and isinstance(getattr(stack or self.memory, "db", None), Database)

    # ================================================================ 决策
    def evaluate(
        self,
        conversation_id: str,
        last_user_at: datetime | None,
        *,
        stack: MemoryStack | None = None,
        daily_max: int | None = None,
        scheduled: bool = False,
    ) -> Decision:
        self.stats["evaluated"] += 1
        settings = self.settings

        if self.uses_contact_chain(stack):
            from app.proactive.contact import snapshot

            active = stack or self.memory
            chain = snapshot(active, conversation_id)
            if not settings.proactive_enabled:
                return Decision(False, "主动联系已关闭")
            if self.clock.moment().is_sleeping:
                return Decision(False, "睡眠时段，主链保留")
            if chain and self.clock.now().timestamp() < chain["next_at"]:
                return Decision(False, "等待她留下的下一次联系机会")
            return Decision(True, "可以唤醒角色作判断，不代表一定发送", trigger="联系主链", intent="自然想起")

        if not settings.proactive_enabled:
            return Decision(False, "主动消息已关闭")

        moment = self.clock.moment()
        if moment.is_sleeping:
            return Decision(False, "睡眠时段")

        active = stack or self.memory
        if not (active.role_snapshot().character if hasattr(active, "role_snapshot") else active.state.get()).is_free:
            return Decision(False, "她正在忙，先不主动打扰")

        if scheduled:
            store = (stack or self.memory).store
            unanswered = store.proactive_streak(conversation_id)
            if unanswered >= settings.proactive_max_unanswered:
                return Decision(False, f"[PASS] 连着 {unanswered} 条没被回应，先安静")
            return Decision(
                True,
                "到点了（定时会话）",
                trigger="定时会话",
                intent="按设定的时间开口",
                weight=1.0,
            )

        limit = rhythm.limit(settings, settings.proactive_daily_max if daily_max is None else daily_max)
        store = (stack or self.memory).store
        sent_today = store.proactive_sent_today(self.clock.day_start_epoch())
        if sent_today >= limit:
            return Decision(False, f"今天已经开口 {sent_today} 次，到上限了")

        remaining = self.cooldown.remaining_seconds(COOLDOWN_NAME)
        if remaining > 0:
            return Decision(False, f"冷却中（还有 {remaining / 60:.0f} 分钟）")

        unanswered = store.proactive_streak(conversation_id)
        if unanswered >= settings.proactive_max_unanswered:
            return Decision(False, f"[PASS] 连着 {unanswered} 条没被回应，先安静")

        idle_minutes = None
        if last_user_at is not None:
            idle_minutes = (self.clock.now() - last_user_at.astimezone(self.clock.tz)).total_seconds() / 60.0
            # 硬性间隔来自配置（后台「主动消息」页可调），不再是代码常量。
            threshold = float(settings.proactive_idle_minutes)
            if idle_minutes < threshold:
                return Decision(
                    False,
                    f"他 {idle_minutes:.0f} 分钟前才说过话（不到 {threshold:.0f} 分钟）",
                )

        from app.memory.db import Database

        db = getattr(active, "db", None)
        if isinstance(db, Database) and getattr(settings, "companion_enabled", False):
            ready = db.query_one("SELECT reason FROM companion_tasks WHERE world_id=? AND status='ready'"
                                 " ORDER BY at LIMIT 1", (active.world_id,))
            if ready:
                return Decision(True, "想起先前的念头", trigger="自己的生活", intent=ready["reason"], weight=1.0)

        # 时段权重：傍晚和晚上更容易想起他
        weight = hour_weight(moment.dt.hour)
        if weight <= 0:
            return Decision(False, "这个点她不会开口")

        # 越久没说话，越有理由开口（上限 1.6 倍）
        idle_boost = 1.0
        if idle_minutes is not None:
            idle_boost = min(1.6, 1.0 + idle_minutes / (24 * 60))
        probability = min(0.9, weight * idle_boost * 0.35)

        if random.random() > probability:
            return Decision(False, f"这次没轮到（概率 {probability:.2f}）", weight=weight)

        trigger, intent = self._pick_intent(idle_minutes)
        return Decision(True, f"可以开口（{intent}）", trigger=trigger, intent=intent, weight=weight)

    def _pick_intent(self, idle_minutes: float | None) -> tuple[str, str]:
        """挑一个开口的理由。用生活状态和记忆做素材，而不是随机问候。"""
        if idle_minutes is None or idle_minutes > 12 * 60:
            return "久未联系", "很久没说话了"
        if idle_minutes > 3 * 60:
            return "近期记忆", "轻轻想起最近发生的一小段对话"
        return "生活状态", "随手分享一下此刻在做什么"

    # ================================================================ 生成
    def build_prompt(
        self,
        decision: Decision,
        recalled: RetrievalResult,
        context_line: str,
        *,
        stack: MemoryStack | None = None,
        conversation_id: str = "",
        life_events: list[LifeEvent] | None = None,
        plan_reference: str = "",
        track_usage: bool = True,
    ) -> str:
        """构造主动消息的 system event。

        结构照搬桌宠的「主动对话」模板——它已经验证过能有效抑制尬聊。
        """
        active = stack or self.memory
        moment = self.clock.moment()
        state_line = active.state.status_line(state=active.role_snapshot().character) if hasattr(active, "role_snapshot") else active.state.status_line()
        unanswered = active.store.proactive_streak(conversation_id)

        parts = [
            self._persona_text(),
            "【主动对话】",
            f"主动意图：{decision.intent}",
            "发言对象：他",
            f"当前生活状态：{context_line}",
            f"当前状态栏：{state_line}",
            f"当前打扰判断：程序门槛已通过；未回应主动消息 {unanswered}/{self.settings.proactive_max_unanswered}；他有一阵子没说话了",
            f"时间：{moment.short_line()}",
        ]
        if plan_reference:
            parts.append(plan_reference)
        parts.append("内部状态和计划只用于判断，最终只说自然、完整的话；不能朗读字段或把生活事项加书名号。")
        parts.append(
            "这是一轮新的主动开口机会，不是重新回答上一条用户消息。"
            "历史中的assistant消息都已经发送过，[原消息时间]只用于定位旧消息，不能出现在正文。"
            "不要复制旧回复或重复当时的动作。新的表达不要求发生新的事件："
            "可以基于此刻状态说一个尚未说过的感受，或接回他明确提过、尚未聊完的话题。"
            "过去提过的事情不等于现在仍在进行；没有合适表达时保留完整 JSON 对象，台词与动作留空。"
        )
        if bool(getattr(self.settings, "life_schedule_templates_enabled", False)):
            try:
                template_line = active.life_block() if hasattr(active, "role_snapshot") else ""
                if template_line:
                    parts.append(template_line)
            except Exception:  # noqa: BLE001 - 背景失败不影响主动消息
                log.debug("读取主动消息日程背景失败", exc_info=True)
        # 与普通回复使用同一份已启用习惯；不触发复盘，不增加模型调用。
        habits_block = getattr(active, "habits_block", None)
        if habits_block is not None:
            parts.append(habits_block())
        parts.append(active.key_info(include_habits=False))

        if decision.trigger == "久未联系":
            parts.append("情境线索：你们有一段时间没联系了。可以轻轻提一句，但不要显得在埋怨。")

        if life_events:
            parts.append(
                "生活里刚发生的具体事（优先从这里挑一件讲，不要编）："
                + "；".join(event.note for event in life_events[:3])
            )
            parts.append(
                "这些是角色生活记录，日期不是现在的事件不能当作刚发生。"
                "进展不合适时可改用当前状态或未完的话题，不必强行分享。"
            )
            articles = [event for event in life_events[:3] if event.kind == "reading_found"]
            if articles:
                parts.append(READING_INTRO + "分享其中一篇时，把对应素材编号填入内部 JSON 字段 reading_material_id，正文不读编号。"
                             + " ".join(f"素材 {event.id}：{event.note}" for event in articles))
        else:
            parts.append("本轮没有近期未分享的角色事件；仍可依据当前状态或明确的共同话题自然开口，不虚构新事件。")

        if not recalled.is_empty():
            parts.append(active.render_block(recalled, **({} if track_usage else {"track_usage": False})))

        parts.extend(
            [
                "证据边界：只能引用他明确说过的事实，不要推断他的人格、习惯、心理模式或长期状态。"
                "可以轻轻接回明确说过的小事，但不要像读日志。",
                "当前说话人格：若叶睦 (Mutsumi)",
                "说话要求：保持 v6.1 的静气与直线口语，不堆劝慰，不重复上一轮的神态或道具。"
                "绝对不要问「在干嘛」这种没信息量的问题。",
                "屏幕、天气和媒体只是外部观察，不能说成你亲身做过的事。"
                "后台已经检查作息和联系间隔，不要仅因为他没有刚发消息就认定不能主动联系。"
                "沉默出口：如果这次只是机械问候、重复关心、没有具体可表达的内容、会打扰他、"
                "或者你只是想说一句套话，就填空台词和动作，emotion 设为 silent。",
                "有自然想说的事时，按 v6.1 写在 reply_bubbles，动作单列 action，外层须是包含全部键的 JSON 对象。"
            ]
        )
        return "\n".join(part for part in parts if part)

    def _persona_text(self) -> str:
        """角色卡正文。取不到就返回空串——但这是异常状态，不能当常态。

        主动消息和日常回复用的是同一份人设：她不会因为「这次是她先开口」
        就变成另一个人。
        """
        if self.persona is None:
            return ""
        try:
            return self.persona.load().text
        except Exception:  # noqa: BLE001 - 人设读不出来也不该让主动消息崩掉
            log.warning("主动消息读取人设失败", exc_info=True)
            return ""

    # ================================================================ 执行
    async def run_once(
        self,
        *,
        conversation_id: str,
        last_user_at: datetime | None,
        send: bool,
        stack: MemoryStack | None = None,
        daily_max: int | None = None,
        scheduled: bool = False,
        contact_source: str = "",
        expected_version: int | None = None,
    ) -> ProactiveOutcome:
        """检定并（可选）发送一次。**全程串行**。

        为什么要加锁：判定读的是「今天已经发了几条」「连发几条没人理」，
        发送成功后才写日志。两个调用并发时（定时任务 + 后台「立即发送」，
        或者连点两次按钮）会同时看到「还没到上限」，然后各发一条——
        用户定下的「发满 2 条就闭嘴」「每天 20 条」就被绕过去了。
        """
        async with self._lock:
            if contact_source == "manual" or self.uses_contact_chain(stack):
                from app.proactive.contact import preview, run

                active = stack or self.memory
                if not send:
                    return await preview(self, active, conversation_id)
                return await run(self, active, conversation_id, send=True, force=scheduled,
                                 source=contact_source or ("immediate" if scheduled else ""),
                                 daily_max=None if scheduled or contact_source == "manual" else daily_max,
                                 expected_version=expected_version)
            from contextlib import nullcontext

            from app.life.timeline import decision as role_decision
            coordinator = getattr(self, "coordinator", None)
            scope = (coordinator.events.open("定时会话" if scheduled else "主动联系", conversation_id)
                     if coordinator and send else nullcontext())
            with scope as event, role_decision(stack or self.memory, self.clock.now()):
                if event and event.interrupted:
                    return ProactiveOutcome(Decision(False, event.interrupted)).supersede(event.interrupted)
                return await self._run_once_locked(
                    conversation_id=conversation_id,
                    last_user_at=last_user_at,
                    send=send,
                    stack=stack,
                    daily_max=daily_max,
                    scheduled=scheduled,
                )

    async def _run_once_locked(
        self,
        *,
        conversation_id: str,
        last_user_at: datetime | None,
        send: bool,
        stack: MemoryStack | None = None,
        daily_max: int | None = None,
        scheduled: bool = False,
    ) -> ProactiveOutcome:
        active = stack or self.memory
        decision = self.evaluate(
            conversation_id, last_user_at, stack=active, daily_max=daily_max, scheduled=scheduled
        )
        outcome = ProactiveOutcome(decision=decision)

        if not decision.should:
            is_pass = decision.reason.startswith("[PASS]")
            active.store.log_proactive(
                trigger="evaluate",
                intent=decision.intent,
                decision="pass" if is_pass else "blocked",
                note=decision.reason,
            )
            if is_pass:
                self.stats["passed"] += 1
            else:
                self.stats["blocked"] += 1
            self.last = outcome
            return outcome

        role = active.role_snapshot() if hasattr(active, "role_snapshot") else None
        coordinator = getattr(self, "coordinator", None)
        ticket = coordinator.plan("常规主动联系", active, conversation_id, role) if send and coordinator and role else None
        if ticket and not ticket.valid():
            return outcome.supersede(ticket.reason)
        state = role.character if role else active.state.get()
        context_line = f"{state.activity}（{state.location}）"
        weather = getattr(self, "weather", None)
        if weather is not None:
            snapshot = weather.cached()
            if snapshot is not None:
                context_line = f"{context_line}；天气：{snapshot.summary_line()}"
        media = getattr(self, "media", None)
        if media is not None:
            media_line = media.last_line()
            if media_line:
                context_line = f"{context_line}；{media_line}"
        selected_check = None
        plan_reference = ""
        try:
            from app.life.plan_lifecycle import context_line as plan_status_context

            plan_reference = plan_status_context(active.db, active.world_id, include_active=False)
            if decision.trigger != "生活状态":
                selected_check = choose_check(active.db, active.world_id, self.clock.now())
                if selected_check:
                    plan_reference += "\n" + reference(selected_check)
        except Exception:  # noqa: BLE001 - 计划只是话题，失败不影响主动消息
            log.debug("读取计划失败", exc_info=True)
        from app.life.time import local_time

        # 感知高频写入，必须先在查询中过滤，不能让它挤掉角色自己的进展。
        candidates = pending_shares(active.db, limit=12, world_id=active.world_id,
                                    exclude_kinds=("observation", "media"))
        shares = []
        for event in candidates:
            try:
                age = (local_time(self.clock.now(), self.settings.timezone)
                       - local_time(datetime.fromisoformat(event.at), self.settings.timezone)).total_seconds()
            except (ValueError, TypeError):
                continue
            if 0 <= age <= 86400:
                shares.append(event)
        shares = shares[:3]
        # 检索词必须取**这个分区**的状态：`_recall_query` 不传 stack 就退回 default，
        # 于是她在这种场景下想起的是别人分区的事（甚至什么都想不起来）。
        query = self._recall_query(context_line, decision, active)
        frame = build_frame(stack=active, history=None, conversation_id=conversation_id, receipts=[],
                            limit=self.settings.history_turns, now=self.clock.now(), timezone=self.settings.timezone)
        if decision.trigger != "生活状态":
            query = '\n'.join([*(entry.content[:180] for entry in frame.entries[-6:] if entry.role == 'user'), query])
        from app.companion.runtime import available
        from app.memory.retrieval import RetrievalResult
        recalled = RetrievalResult()
        if getattr(self.settings, "companion_memory_mode", "legacy") == "legacy" or not available(active.consolidator.models, active):
            recalled = await active.recall(query, budget_tokens=min(2400, self.settings.recall_budget_tokens),
                                          **({} if send else {"track_usage": False}))
        from app.memory.habit_selection import choose
        await choose(active, "\n".join([decision.intent, context_line, plan_reference, *(s.note for s in shares)]), mode="主动联系")
        prompt = self.build_prompt(
            decision,
            recalled,
            context_line,
            stack=active,
            conversation_id=conversation_id,
            life_events=shares,
            plan_reference=plan_reference, track_usage=send,
        )
        if isinstance(active, MemoryStack):
            from app.memory.understanding import correction
            prompt += "\n" + role_context(active.role_snapshot(), conversation_id)
            prompt += "\n" + correction(active.db, active.world_id, conversation_id, query + "\n" + prompt)
        from app.companion.state import CONTACT_SCENE_GUIDANCE, contact_scene

        scene = contact_scene(active.role_snapshot() if isinstance(active, MemoryStack) else None, conversation_id)
        from app.core.time_awareness import guidance as time_guidance
        prompt += "\n" + time_guidance(self.clock,self.clock.now())
        prompt += "\n" + CONTACT_SCENE_GUIDANCE[scene]
        from app.companion.visual import guidance
        prompt += "\n" + guidance(self.sender, scene, proactive=True)

        try:
            from app.companion.runtime import chat as companion_chat
            from app.memory.db import Database

            db = getattr(active, "db", None)
            ready_ids = [int(row["id"]) for row in db.query(
                "SELECT id FROM companion_tasks WHERE world_id=? AND status='ready' AND at<=? ORDER BY at LIMIT 8",
                (active.world_id, frame.now.timestamp()))] if isinstance(db, Database) else []

            result = await companion_chat(
                active.consolidator.models,
                [
                    {"role": "system", "content": prompt},
                    *frame.messages,
                    {"role": "user", "content": "（历史对话已结束。现在判断是否有新的主动内容，"
                     "可以依据此刻状态或明确的未完话题自然联系他；不要重新回答旧消息或复制已发送的话。"
                     "确实没有适合表达的内容时保持安静，仍返回完整 JSON 对象。）"},
                ],
                json_mode=False, stack=active, conversation=conversation_id, now=self.clock.now(), read_only=not send,
            )
        except Exception as exc:
            self.stats["errors"] += 1
            outcome.blocked_reason = f"{type(exc).__name__}: {exc}"
            log.warning("主动消息生成失败: %s", outcome.blocked_reason)
            return outcome

        from app.companion.state import commit_reply, finish_ready

        if ticket and not ticket.valid():
            return outcome.supersede(ticket.reason)
        from app.llm.output import parse_reply
        from app.llm.protocol import clean_reply

        raw = result.text.strip()
        reply = clean_reply(parse_reply(raw))
        if parse_pass(raw) or reply.is_pass:
            if send:
                finish_ready(active, frame.now, ready_ids)
            if send and isinstance(active, MemoryStack):
                commit_reply(active, active.role_snapshot(), reply.state_update, self.clock.now(), conversation=conversation_id)
            outcome.blocked_reason = "模型选择 [PASS]"
            self.stats["passed"] += 1
            active.store.log_proactive(
                trigger=decision.trigger, intent=decision.intent, decision="pass", note=raw[:120]
            )
            self._record(decision, outcome, recalled, raw)
            self.last = outcome
            return outcome

        report = inspect(reply, current="")
        if report.needs_regeneration:
            # 主动开口本来就是可选的：宁可不说话，也绝不发一句出戏的话。
            outcome.blocked_reason = f"出口守卫拦下：{report.summary()}"
            self.stats["blocked"] += 1
            active.store.log_proactive(
                trigger=decision.trigger, intent=decision.intent, decision="blocked",
                note=outcome.blocked_reason,
            )
            perspective().record(
                "主动消息被出口拦下",
                body=f"原始输出: {raw[:200]}",
                原因=outcome.blocked_reason,
            )
            self._record(decision, outcome, recalled, raw)
            self.last = outcome
            return outcome

        autofix(reply)
        text = "\n".join(reply.outgoing_bubbles()).strip()
        if not text and reply.wants_sticker:
            text = "拟用表情表达：" + (reply.send_sticker or reply.sticker_intent)
        if not text:
            outcome.blocked_reason = "模型没有可发送正文，本次不主动打扰"
            self.stats["blocked"] += 1
            self._record(decision, outcome, recalled, raw)
            self.last = outcome
            return outcome

        recent_texts = self._recent_sent_texts(active, conversation_id)
        idle_minutes = None
        if last_user_at is not None:
            idle_minutes = (self.clock.now() - last_user_at.astimezone(self.clock.tz)).total_seconds() / 60.0

        verdict = evaluate(
            text,
            recent_texts=recent_texts,
            minutes_since_user=idle_minutes,
            consecutive_unanswered=active.store.proactive_streak(conversation_id),
            # 出口闸门和决策闸门必须用同一个门槛（配置项），否则改了一个漏一个
            idle_enough_min=float(self.settings.proactive_idle_minutes),
            max_unanswered=self.settings.proactive_max_unanswered,
            history_echo="history_annotation_removed" in reply.warnings,
        )
        if verdict.blocked:
            outcome.blocked_reason = verdict.reason
            self.stats["blocked"] += 1
            active.store.log_proactive(
                trigger=decision.trigger, intent=decision.intent, decision="pass",
                text=text[:200], note=verdict.reason,
            )
            perspective().record(
                "主动消息被出口拦下",
                body=f"拟发: {text[:200]}",
                原因=verdict.reason,
                撞上=verdict.matched or "—",
            )
            self._record(decision, outcome, recalled, raw)
            self.last = outcome
            return outcome

        outcome.text = text
        if not send:
            self.last = outcome
            return outcome

        if (selected_check and asked_selected_plan(selected_check, raw, text)
                and not check_still_current(active.db, selected_check)):
            outcome.blocked_reason = "计划在生成期间已更新，取消本次追问"
            self.stats["blocked"] += 1
            self._record(decision, outcome, recalled, raw)
            self.last = outcome
            return outcome
        from app.companion.delivery import send as deliver

        article = None
        if any(event.kind == "reading_found" for event in shares):
            try:
                selected = json.loads(_extract_json_object(raw) or "{}").get("reading_material_id")
            except ValueError:
                selected = None
            if type(selected) is int:
                article = reading_material(shares, [selected])
        delivery = await deliver(sender=self.sender, recipient=Recipient.from_conversation_id(conversation_id),
                                 reply=reply, stack=active, settings=self.settings, now=self.clock.now(),
                                 tts=getattr(self, "tts", None), scene=scene, ticket=ticket, proactive=True,
                                 preflight=ticket.valid if ticket else None,
                                 reading_id=article.details["reading_id"] if article else None)
        if delivery.status == "cancelled" and not delivery.delivered:
            return outcome.supersede(ticket.reason if ticket else "")
        sent = delivery.status == "confirmed"
        if sent:
            finish_ready(active, frame.now, ready_ids)
            if isinstance(active, MemoryStack):
                commit_reply(active, role, reply.state_update, self.clock.now(), conversation=conversation_id)
        text = "\n".join(delivery.delivered)
        outcome.text = text
        outcome.sent = sent
        active.store.log_proactive(
            trigger=decision.trigger, intent=decision.intent, decision="sent" if sent else "blocked", text=text
        )
        if sent:
            from app.life.plans import mark_checked

            if (selected_check and asked_selected_plan(selected_check, raw, text)
                    and check_still_current(active.db, selected_check)):
                mark_checked(active.db, selected_check, now=self.clock.now())
            mark_shared_for_text(active.db, [event for event in shares if event.kind != "reading_found"], text)
            if article:
                record_delivery(active.db, [article.id], self.clock.now())
            self.stats["spoke"] += 1
            self.cooldown.touch(COOLDOWN_NAME, self.settings.proactive_cooldown_min * 60)
            # 她自己说的话也要进历史，否则下一轮"她"会不知道自己说过什么
            if getattr(active, "db", None) is not None:
                active.record_message(conversation_id, "assistant", text, is_proactive=True, meta=delivered_metadata(delivery.metadata(), reply))
            else:
                active.record_message(conversation_id, "assistant", text, is_proactive=True)
            if self.on_reply is not None:
                try:
                    self.on_reply(reply, conversation_id, active.world_id, text)
                except Exception:
                    log.exception("主动回复表现联动失败（不影响已发送的消息）")
        self._record(decision, outcome, recalled, raw)
        self.last = outcome
        return outcome

    # ================================================================ 辅助
    def _recent_sent_texts(self, active: MemoryStack, conversation_id: str) -> list[str]:
        """同一会话的正常回复也不能作为新主动消息再发一次。"""
        texts = [item["text"] for item in active.store.recent_proactive(limit=8, sent_only=True)
                 if item["text"]]
        texts.extend(message.content for message in active.store.recent_messages(conversation_id, limit=60)
                     if message.role == "assistant")
        # 一条存储回复可能包含多条气泡，模型只照抄其中一条时也需要识别。
        return list(dict.fromkeys([*texts, *(line.strip() for text in texts for line in text.splitlines()
                                           if line.strip())]))

    def _recall_query(self, context_line: str, decision: Decision, stack: MemoryStack | None = None) -> str:
        state = (stack or self.memory).state.get()
        return " ".join(
            part
            for part in (context_line, state.recent_note, state.keywords, decision.intent)
            if part
        )

    def _record(self, decision: Decision, outcome: ProactiveOutcome, recalled: RetrievalResult, raw: str) -> None:
        perspective().record(
            "主动消息",
            body=(
                f"决策: {decision.line()}\n"
                f"意图: {decision.intent} / 来源: {decision.trigger}\n"
                f"发出: {outcome.text or '（未开口）'}\n"
                f"拦截: {outcome.blocked_reason or '—'}"
            ),
            原始输出=raw[:200],
            召回=f"固定 {len(recalled.pinned)} / 事实 {len(recalled.facts)} / 情景 {len(recalled.episodes)}",
        )

    def mark_answered(self, conversation_id: str, *, world_id: str | None = None) -> None:
        """用户回话了 —— 把最近的主动消息标记为「被回应」。

        **注意：这已经不再影响闭嘴判定。** 判定改用 `store.proactive_streak()`，
        它直接看会话历史（因为这里会把最近 3 条整批标记掉，拿它当判据会让
        「连发 N 条没人理就闭嘴」永远不成立）。

        保留这一步是因为 `replied_within_min` 仍是个有用的观测值
        （平均多久被回应）。记忆按对象分区，「被回应」也按分区各自统计。
        """
        store = self.memory.store if world_id is None else self.memory.for_world(world_id).store
        if self.uses_contact_chain():
            from app.proactive.contact import answered

            active = self.memory if world_id is None else self.memory.for_world(world_id)
            answered(active, conversation_id, self.clock.now(), 0)
        rows = store.db.query(
            "SELECT id, epoch FROM proactive_log WHERE world_id = ? AND decision = 'sent'"
            " AND replied_within_min IS NULL ORDER BY epoch DESC LIMIT 3",
            (store.world_id,),
        )
        if not rows:
            return
        now = self.clock.now().timestamp()
        for row in rows:
            minutes = int(max(0, now - float(row["epoch"])) // 60)
            store.db.execute(
                "UPDATE proactive_log SET replied_within_min = ? WHERE id = ?", (minutes, row["id"])
            )
        del conversation_id

    def snapshot(self, *, stack: MemoryStack | None = None, conversation_id: str = "") -> dict[str, object]:
        """给后台看的运行快照。

        `stack` 决定「今日已发 / 连续未回应」按哪个分区统计。不传就是 `default`
        分区——线上真实数据都在联系人自己的分区里，那样界面会永远显示 0。
        """
        store = (stack or self.memory).store
        chain = {}
        followups = []
        contact_chain = self.uses_contact_chain(stack)
        if contact_chain or conversation_id:
            from app.proactive.contact import ensure_schema

            ensure_schema(store.db)
            scope = " AND conversation_id=?" if conversation_id else ""
            params = (store.world_id, conversation_id) if conversation_id else (store.world_id,)
            row = store.db.query_one("SELECT * FROM contact_chain WHERE world_id=?" + scope + " ORDER BY next_at LIMIT 1", params)
            chain = dict(row) if row and (contact_chain or row["source"] == "manual") else {}
            followups = [dict(row) for row in store.db.query(
                "SELECT id,topic,quote,at,status,closed_reason FROM contact_followups"
                " WHERE world_id=? AND status='pending'" + scope + " ORDER BY at,id", params,
            )]
        return {
            **self.stats,
            "enabled": self.settings.proactive_enabled,
            "dailyMax": self.settings.proactive_daily_max,
            "sentToday": store.proactive_sent_today(self.clock.day_start_epoch()),
            "cooldownRemainingSeconds": 0 if contact_chain or chain else int(self.cooldown.remaining_seconds(COOLDOWN_NAME)),
            "unanswered": chain.get("unanswered", store.proactive_streak()),
            "lastDecision": self.last.decision.line() if self.last else "",
            "lastText": self.last.text if self.last else "",
            "hourWeight": hour_weight(self.clock.now().hour),
            "mode": "contact_chain" if contact_chain else "legacy",
            "chain": chain,
            "nextAt": datetime.fromtimestamp(chain["next_at"], self.clock.tz).isoformat() if chain else "",
            "nextReason": chain.get("reason", "启动后建立联系主链"),
            "minimumIntervalMinutes": 0 if contact_chain else self.settings.proactive_cooldown_min,
            "followups": followups,
        }
