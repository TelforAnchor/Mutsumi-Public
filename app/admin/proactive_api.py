"""主动消息与表情包的管理接口。"""

from __future__ import annotations

import asyncio
import json
import math
from datetime import datetime, timedelta
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from app.admin.api import Ctx
from app.companion import learning
from app.companion.reading_records import ARTICLE_FILTER, normalize_reading_record, reading_display_fields
from app.core.logging import get_logger
from app.life.facts import aware
from app.life.reminder_delivery import PENDING
from app.memory.stack import MemoryStack
from app.proactive.topics import ACTIVITIES, hour_weight

router = APIRouter(prefix="/api/proactive", tags=["proactive"])
logger = get_logger("admin.proactive")

def _fallback_peer(context: Ctx) -> int:
    partner = context.access.owner()
    return partner.peer_id if partner else 0


def _stack_for(context: Ctx, conversation_id: str) -> MemoryStack:
    partner = context.access.owner()
    if not partner or conversation_id != partner.key:
        raise HTTPException(status_code=400, detail="仅支持已设置的本人私聊")
    return context.memory.for_world(partner.world_id)


class CareIn(BaseModel):
    policy: Literal["gentle", "natural", "extended"]
    reflect: bool
    resumeEvidence: int | None = None
    reconsider: tuple[int, int] | None = None


@router.put("/care")
async def change_care(context: Ctx, payload: CareIn):
    from app.memory import compiler
    from app.proactive.contact import care_view, initialize

    owner = context.access.owner()
    if not owner:
        raise HTTPException(400, "请先设置联系人")
    stack = _stack_for(context, owner.key)
    db, world, now = stack.db, stack.world_id, context.clock.now()
    with db.write():
        chain = initialize(stack, owner.key, now, 0)
        if payload.resumeEvidence is not None:
            view = care_view(stack, owner.key, chain, now)
            if view.get("signalId") != payload.resumeEvidence or not view["blocked"]:
                raise HTTPException(409, "近况已变化，请刷新")
            db.set_meta(f"care-dismiss:{world}:{owner.key}", str(payload.resumeEvidence))
        if payload.reconsider:
            item = next((r for r in compiler.reflections(db, world, now)
                         if (r["id"], r["source_message_ids"][-1]) == payload.reconsider), None)
            if not item:
                raise HTTPException(409, "挂念已变化，请刷新")
            db.set_meta(compiler._reflection_key(world, item), "")
        db.set_meta(f"care-policy:{world}", payload.policy)
        db.set_meta(f"reflection-disabled:{world}", "" if payload.reflect else "1")
        db.execute("UPDATE contact_chain SET version=version+1,lease='',lease_until=0 "
                   "WHERE world_id=? AND conversation_id=?", (world, owner.key))
    return {"ok": True}


class TriggerIn(BaseModel):
    conversationId: str = ""
    send: bool = Field(default=False, description="true 会真的发出去；默认只预演")


def _activity_report(ctx, stack, now, autonomy, chain):
    """Join existing decision journals without advancing any scheduler or loading media."""
    cfg, db = ctx.settings, stack.db
    private = json.loads(db.get_meta(f"private-life:{stack.world_id}") or "{}")
    share = json.loads(db.get_meta(f"event-share:{stack.world_id}") or "{}")
    timeline = []
    for group, state in (("联系", autonomy), ("自主生活", private), ("空间", share)):
        for r in state.get("checks", []):
            # Do not forward model input, queries, drafts or the full private state.
            entry = {k: r[k] for k in ("at", "status", "action", "edge", "sent", "phase", "decision",
                                       "execution", "reason", "options", "readingBlock", "count") if k in r}
            entry["group"] = group
            if r.get("read"):
                entry["readId"] = r["read"].get("id")
            timeline.append(entry)
    timeline.sort(key=lambda r: r.get("at", ""), reverse=True)
    today = now.date().isoformat()
    daily = [r for r in timeline if r.get("at", "").startswith(today)]
    options = json.loads(db.get_meta(f"visual44:{stack.world_id}:options") or "{}")
    visuals = getattr(ctx, "visuals", None)
    if visuals and isinstance(getattr(visuals, "options", None), dict):
        options = visuals.options
    scenes = []
    if db.scalar("SELECT count(*) FROM sqlite_master WHERE type='table' AND name='scene_images'"):
        scenes = [dict(r) for r in db.query("SELECT at,state,reason FROM scene_images ORDER BY rowid DESC LIMIT 8")]
    manual = chain and chain.get("source") == "manual"
    scheduled = {"手动联系": (chain or {}).get("next_at")} if manual else {
        "暂留念头": autonomy.get("return_at"), "暂缓复看": autonomy.get("defer_until"),
        "联系后再看": autonomy.get("contact_at") if chain and chain.get("next_at") == autonomy.get("contact_at") else None}
    due = min(((at, name) for name, at in scheduled.items() if at), default=(None, "等新线索"))
    return {
        "timeline": timeline[:60], "scenes": scenes,
        "next": due[0], "trigger": due[1], "privateReturn": private.get("return_at") or private.get("defer_until"),
        "readingOffered": sum(bool({"read_full", "read_glance"}.intersection(r.get("options", []))) for r in daily),
        "readingSelected": sum(r.get("action") in ("read_full", "read_glance") for r in daily),
        "readingSaved": sum(bool(r.get("readId")) for r in daily),
        "settings": {"阅读": cfg.schedule_reading_enabled and cfg.life_schedule_enabled,
                     "空间动态": cfg.moments_enabled, "生图总开关": cfg.image_gen_enabled,
                     "现场画面": bool(options.get("scene_enabled")), "动态配图": cfg.moments_auto_image,
                     "首次上线问候": cfg.proactive_greet_daily, "睡前晚安": cfg.proactive_bedtime_daily},
    }


@router.get("/status")
async def status(context: Ctx, conversationId: str = Query(default="")) -> dict[str, Any]:
    """主动消息运行快照。

    `conversationId` 决定「今日已发 / 连续未回应」按哪个分区统计：不传时退回
    默认私聊对象——早先固定读 `default` 分区，而线上真实数据都在联系人自己的
    分区里，界面于是永远显示 0。
    """
    conversation_id = conversationId or (
        f"private:{_fallback_peer(context)}" if _fallback_peer(context) else ""
    )
    stack = _stack_for(context, conversation_id) if conversation_id else None
    payload = context.proactive.snapshot(stack=stack, conversation_id=conversation_id)
    payload["conversationId"] = conversation_id
    payload["timezone"] = context.settings.timezone
    payload["scheduleEnabled"] = context.settings.proactive_schedule_enabled
    from app.companion.initiative import report
    payload["initiative"] = report(context, context.clock.now())
    payload["scheduleTimes"] = context.settings.proactive_schedule_times
    active = stack or context.memory
    autonomy = json.loads(active.db.get_meta(f"autonomy:{active.world_id}") or "{}")
    from app.life import shared
    payload["sharedChecks"] = [
        {k: item[k] for k in ("title","state","check","reason","quiet","end")}
        for item in shared.unfinished(active,context.clock.now())[:5]
    ] if shared.load(active) and context.settings.life_appointments_enabled else []
    payload["autonomy"] = {key: autonomy.get(key) for key in
                           ("at", "next", "action", "reason", "status", "execution_reason", "contact_at", "defer_until")}
    from app.companion import interaction
    if stack and payload["initiative"]["eventMode"]:
        now = context.clock.now()
        role = stack.role_snapshot(now)
        visit = interaction.opportunity(role, now, context.settings)
        wish = interaction.active_wish(autonomy, now, context.settings.contact_wish_enabled, conversation_id, visit[:4])
        payload["interaction"] = {
            "scope": interaction.scope(role, conversation_id), "edge": visit[-2],
            "wish": wish.get("text", ""), "expires": wish.get("expires"),
            "wishKind": wish.get("kind", ""), "wishWhen": wish.get("when", ""),
            "returnAt": autonomy.get("return_at"), "forms": interaction.FORMS,
            "settings": {k: getattr(context.settings, k) for k in (
                "contact_life_enabled", "contact_gesture_enabled", "contact_wish_enabled", "contact_near", "contact_remote")},
        }
    checks = autonomy.get("checks", [])
    payload["autonomy"]["checks"] = list(reversed(checks))
    today = context.clock.now().date().isoformat()
    payload["dailyActivity"] = {
        "decisions": active.db.scalar("SELECT count(*) FROM proactive_log WHERE world_id=? AND substr(iso,1,10)=?",
                                      (active.world_id, today)),
        "watch": active.db.scalar("""SELECT count(*) FROM messages WHERE world_id=? AND substr(iso,1,10)=?
            AND is_proactive=1 AND json_valid(meta_json) AND json_extract(meta_json,'$.source')='companion_watch'""",
                                  (active.world_id, today)),
    }
    chain = payload["chain"]
    if payload["initiative"]["eventMode"]:
        detail = _activity_report(context, active, context.clock.now(), autonomy, chain)
        payload["activityReport"] = detail
        if context.settings.resource_game_mode or context.settings.companion_watch_enabled:
            detail["pause"] = "实时陪伴期间暂停独立阅读与动态选材"
        elif context.clock.moment(context.clock.now()).is_sleeping:
            detail["pause"] = "睡眠期间暂停自主活动"
        elif stack and (role.availability not in {"free", "break"} or
                        (role.phase or {}).get("journey") or (role.phase or {}).get("interrupted")):
            detail["pause"] = "独立阅读与动态等待可用的空闲时段"
    if coordinator := getattr(context, "coordinator", None):
        payload["coordination"] = coordinator.status()
        payload["events"] = coordinator.events.status()
    now_at = context.clock.now()
    if stack:
        from app.memory import compiler
        from app.proactive.contact import care_view
        feeling = stack.state.at(now_at)
        payload["care"] = {
            **care_view(stack, conversation_id, chain or {}, now_at),
            "reflect": not stack.db.get_meta(f"reflection-disabled:{stack.world_id}"),
            "reflections": compiler.reflections(stack.db, stack.world_id, now_at),
            "feeling": feeling.sub_mood if feeling.remaining_turns else "",
            "tension": feeling.tension_level, "halfLife": feeling.half_life_minutes,
            "turns": feeling.remaining_turns,
        }
    if payload.get("interaction") and payload["care"].get("allow_meal") and interaction.meal_together(role, visit):
        payload["care"]["blocked"] = ""
    targets = context.access.proactive_targets()
    target = next((target for target in targets if target.key == conversation_id), None)
    if target is not None:
        payload["dailyMax"] = None if payload["initiative"]["unlimited"] else context.access.proactive_quota(target)
    if chain and chain["next_at"] <= now_at.timestamp():
        if not context.settings.proactive_enabled:
            waiting = "主动联系已暂停"
        elif context.clock.moment(now_at).is_sleeping:
            waiting = "睡眠时段"
        elif not context._can_deliver():
            waiting = "等待可用渠道"
        elif context.gateway.busy or context._dialog_lock.locked():
            waiting = "正在处理对话"
        elif payload.get("coordination", {}).get("waiting"):
            waiting = payload["coordination"]["waiting"]
        elif target is None:
            waiting = "当前联系人未允许主动联系"
        elif chain["source"] != "manual" and payload.get("care", {}).get("blocked"):
            waiting = payload["care"]["blocked"]
        elif payload["cooldownRemainingSeconds"] and not payload.get("interaction"):
            waiting = "等待防连发冷却"
        elif chain["lease_until"] > now_at.timestamp():
            waiting = "正在判断是否联系"
        elif chain["source"] != "manual" and (
            active.store.proactive_sent_today(context.clock.day_start_epoch(now_at))
            >= context.access.proactive_quota(target)
        ):
            waiting = "已达今日主动联系额度，等次日恢复"
        elif chain["source"] != "manual" and (autonomy.get("lease_until") or 0) > now_at.timestamp():
            waiting = "自主检定正在进行"
        elif payload["initiative"]["eventMode"] and chain["source"] != "manual":
            waiting = "等待新经历、对话或挂念到期"
        else:
            waiting = "等待后台检定"
        payload["contactWaiting"] = waiting
    scope = " AND r.conversation_id=?" if conversation_id else ""
    from app.life.plans import due_reminders, wake_allowed

    sleeping = context.clock.moment(now_at).is_sleeping
    due = {item.id for item in due_reminders(active.db, now=now_at, timezone=context.settings.timezone)} if sleeping else set()
    rows = active.db.query(
        "SELECT r.id,r.text,r.at,'pending' AS status FROM reminders r"
        " LEFT JOIN plans p ON p.id=r.plan_id AND p.world_id=r.world_id"
        f" WHERE r.world_id=? AND {PENDING}"
        " AND (r.plan_id IS NULL OR (p.status='active' AND p.check_enabled=1))"
        + scope + " ORDER BY r.at,r.id",
        (active.world_id, *((conversation_id,) if conversation_id else ())),
    )
    payload["reminders"] = []
    for row in rows:
        wake = wake_allowed(active.db, row["id"])
        item = {**dict(row), "wake": wake}
        if row["id"] in due and not wake:
            item["status"] = "after_sleep"
        payload["reminders"].append(item)
    from app.proactive.routines import snapshot as routine_status

    payload["routines"] = routine_status(context)
    return payload


class ContactTimeIn(BaseModel):
    nextAt: datetime
    conversationId: str = ""


@router.put("/contact-time")
async def set_contact_time(context: Ctx, payload: ContactTimeIn) -> dict[str, Any]:
    from app.proactive.contact import schedule_manual

    conversation = payload.conversationId or f"private:{_fallback_peer(context)}"
    stack = _stack_for(context, conversation)
    now = context.clock.now()
    when = aware(payload.nextAt, context.settings.timezone)
    if not now <= when <= now + timedelta(days=7):
        raise HTTPException(status_code=422, detail="联系时间须在现在到未来七天之间")
    schedule_manual(stack, conversation, now, when, 0)
    return {"ok": True, "nextAt": when.isoformat(), "source": "manual"}


class ReadingTriggerIn(BaseModel):
    topic: str = Field(default="", max_length=180)


@router.get("/reading/status")
def reading_status(context: Ctx) -> dict[str, Any]:
    stack, settings, clock = context.memory, context.settings, context.clock
    now = clock.now()
    count, last_read = learning.reading_activity(stack, now)
    from app.companion import rhythm
    plan = (dict(next_at=None, updated_at=None, planned_topic="", reason="随经历判断", phase_label="", status="event")
            if rhythm.active(settings) else learning.get_reading_plan(stack, now))
    next_at, updated_at = plan["next_at"], plan["updated_at"]
    daily_max = settings.schedule_reading_daily_max
    soft_remaining = learning.cooldown_seconds(stack, now, last_read)
    remaining = 0.0
    if settings.schedule_reading_enabled and daily_max:
        remaining = soft_remaining
        if count >= daily_max and not rhythm.unlimited(settings):
            tomorrow = clock.start_of_day(now) + timedelta(days=1)
            remaining = max(remaining, tomorrow.timestamp() - now.timestamp())
    rows = stack.db.query(
        f"SELECT id,query,at,content FROM companion_readings WHERE world_id=? AND {ARTICLE_FILTER}"
        " ORDER BY id DESC LIMIT 15", (stack.world_id,),
    )
    readings = []
    for row in rows:
        record = normalize_reading_record(row)
        readings.append({key: record[key] for key in ("id", "query", "at", "source", "origin")} | reading_display_fields(record))
    moments = stack.db.query(
        "SELECT id,at,note,shareable,shared FROM life_events WHERE kind='personal_moment'"
        " AND json_extract(details_json,'$.world_id')=? ORDER BY id DESC LIMIT 10", (stack.world_id,),
    )
    return {
        "enabled": settings.schedule_reading_enabled,
        "cooldownHours": settings.schedule_reading_cooldown_hours,
        "dailyMax": daily_max,
        "freeMomentEnabled": settings.schedule_free_moment_enabled,
        "webResearchModel": settings.web_research_model,
        "readToday": count,
        "lastReadAt": datetime.fromtimestamp(last_read, clock.tz).isoformat() if last_read is not None else "",
        "cooldownRemainingMinutes": math.ceil(remaining / 60),
        "softCooldownMinutes": math.ceil(soft_remaining / 60),
        "nextAt": datetime.fromtimestamp(next_at, clock.tz).isoformat() if next_at is not None else "",
        "nextRemainingMinutes": max(0, math.ceil((next_at - now.timestamp()) / 60)) if next_at is not None else 0,
        "plannedTopic": plan["planned_topic"],
        "planReason": plan["reason"],
        "phaseLabel": plan["phase_label"],
        "planUpdatedAt": datetime.fromtimestamp(updated_at, clock.tz).isoformat() if updated_at is not None else "",
        "recentReadings": readings,
        "recentMoments": [dict(row) for row in moments],
    }


@router.post("/reading/replan")
async def replan_reading(context: Ctx) -> dict[str, Any]:
    await learning.plan_next_reading(context.memory, context.clock.now(), force_refresh=True)
    return reading_status(context)


@router.post("/reading/trigger")
async def trigger_reading(context: Ctx, payload: ReadingTriggerIn | None = None) -> dict[str, Any]:
    try:
        async with asyncio.timeout(180):
            return await learning.study(context.memory, context.clock.now(), force=True,
                                        topic=payload.topic if payload else "")
    except TimeoutError:
        return learning.study_result("timeout", "自主阅读超时，请稍后再试")
    except Exception:
        logger.warning("手动触发阅读失败", exc_info=True)
        return learning.study_result("failed", "自主阅读暂未完成，请检查模型与运行日志")


@router.get("/hour-weights")
async def hour_weights(context: Ctx) -> dict[str, Any]:
    return {"items": [{"hour": hour, "weight": hour_weight(hour)} for hour in range(24)]}


@router.get("/activities")
async def activities(context: Ctx) -> dict[str, Any]:
    return {
        "items": [
            {"text": item.text, "weight": item.weight, "periods": list(item.periods)} for item in ACTIVITIES
        ],
        "current": context.memory.state.get().activity,
    }


@router.get("/log")
async def log(context: Ctx, limit: int = Query(default=50, ge=1, le=300), conversationId: str = Query(default="")) -> dict[str, Any]:
    fallback = _fallback_peer(context)
    if not conversationId and not fallback:
        return {"items": []}
    stack = _stack_for(context, conversationId or f"private:{fallback}")
    return {"items": stack.store.recent_proactive(limit)}


@router.post("/evaluate")
async def evaluate(context: Ctx, conversationId: str = Query(default="")) -> dict[str, Any]:
    """只跑决策，不调模型、不发消息。调参数时最常用。

    `conversationId` 用来指定给谁判定——不传就退回「最近有对话的那个人」。
    **判定必须读那个分区的数据**：`context.memory` 是 `default` 分区，
    线上真实历史都不在那儿，读它等于永远在拿空数据做判定。
    """
    fallback = _fallback_peer(context)
    conversation_id = conversationId or (f"private:{fallback}" if fallback else "")
    if not conversation_id:
        return {"should": False, "reason": "还没有可发送的会话"}

    stack = _stack_for(context, conversation_id)
    decision = context.proactive.evaluate(
        conversation_id, stack.last_user_at(conversation_id), stack=stack
    )
    return {
        "should": decision.should,
        "reason": decision.reason,
        "trigger": decision.trigger,
        "intent": decision.intent,
        "weight": decision.weight,
        "conversationId": conversation_id,
    }


@router.post("/interaction-preview")
async def interaction_preview(context: Ctx) -> dict[str, Any]:
    """Read-only director preview. No chain claims, acting or delivery."""
    from app.companion import initiative, interaction
    from app.proactive.contact import care_view

    stack, now = context.memory, context.clock.now()
    owner = context.access.owner()
    if not owner or owner.world_id != stack.world_id:
        raise HTTPException(status_code=400, detail="尚未配置联系对象")
    role = stack.role_snapshot(now)
    last = json.loads(stack.db.get_meta(f"autonomy:{stack.world_id}") or "{}")
    frame = interaction.context(stack, role, owner.key, now, context.settings, last)
    if role.availability == "sleeping" or context.clock.moment(now).is_sleeping:
        return {"reason": "睡眠时段，保留安静"}
    view = care_view(stack, owner.key, {}, now)
    if view["blocked"] and not (view.get("allow_meal") and interaction.meal_together(
            role, interaction.opportunity(role, now, context.settings))):
        return {"reason": view["blocked"]}
    info = {"relationship": initiative.relationship(stack, owner.key, now),
            "recent_signal": view["kind"], "mood": role.character.mood_text()}
    try:
        choice = await interaction.decide(context.models, frame, info, {},
                                          {"contact_brief", "contact_full", "pass", "defer"})
    except Exception as exc:
        raise HTTPException(status_code=503, detail="本次预演未取得模型结果") from exc
    return {k: choice.get(k) for k in ("action", "form", "topic", "reason", "wish", "next_minutes")}


@router.post("/preview")
async def preview(context: Ctx, conversationId: str = Query(default="")) -> dict[str, Any]:
    """完整跑一次「要不要开口 + 说什么」，但**不发送**。"""
    fallback = _fallback_peer(context)
    conversation_id = conversationId or (f"private:{fallback}" if fallback else "")
    if not conversation_id:
        raise HTTPException(status_code=400, detail="还没有可发送的会话")

    stack = _stack_for(context, conversation_id)
    outcome = await context.proactive.run_once(
        conversation_id=conversation_id,
        last_user_at=stack.last_user_at(conversation_id),
        send=False,
        stack=stack,
    )
    return {
        "should": outcome.decision.should,
        "reason": outcome.decision.reason,
        "intent": outcome.decision.intent,
        "trigger": outcome.decision.trigger,
        "text": outcome.text,
        "blockedReason": outcome.blocked_reason,
        "conversationId": conversation_id,
        "details": outcome.details,
    }


@router.post("/send")
async def send_now(context: Ctx, payload: TriggerIn) -> dict[str, Any]:
    """手动触发一次主动消息。send=false 时只生成不发送。"""
    if payload.send and context.gateway.busy:
        return {"ok": False, "text": "", "blockedReason": "正在交谈，请稍后再考虑联系", "reason": "正在处理新输入"}
    fallback = _fallback_peer(context)
    conversation_id = payload.conversationId or (f"private:{fallback}" if fallback else "")
    if not conversation_id:
        raise HTTPException(status_code=400, detail="没有指定会话，也没有可发送的会话")

    stack = _stack_for(context, conversation_id)
    outcome = await context.proactive.run_once(
        conversation_id=conversation_id,
        last_user_at=stack.last_user_at(conversation_id),
        send=payload.send,
        stack=stack,
        scheduled=True,
    )
    return {
        "ok": outcome.sent,
        "text": outcome.text,
        "blockedReason": outcome.blocked_reason,
        "reason": outcome.decision.reason,
    }


@router.post("/advance-life")
async def advance_life(context: Ctx) -> dict[str, Any]:
    """手动推进一次"正在做的事"。"""
    report = context.life.tick()
    return {"ok": True, "activity": report.activity}


@router.post("/followups/{followup_id}/close")
async def close_followup(context: Ctx, followup_id: int, conversationId: str = Query(default="")) -> dict[str, Any]:
    conversation = conversationId or f"private:{_fallback_peer(context)}"
    stack = _stack_for(context, conversation)
    from app.proactive.contact import ensure_schema

    ensure_schema(stack.db)
    cursor = stack.db.execute("UPDATE contact_followups SET status='closed',closed_reason='用户在后台手动结束'"
                               " WHERE id=? AND world_id=? AND conversation_id=? AND status='pending'",
                               (followup_id, stack.world_id, conversation))
    if cursor.rowcount:
        from app.companion.affairs import changed
        changed(stack.db, stack.world_id)
    return {"ok": bool(cursor.rowcount)}


# ------------------------------------------------------------------ 表情包


@router.get("/stickers")
async def stickers(context: Ctx) -> dict[str, Any]:
    from collections import Counter
    catalog = context.visuals.catalog()
    unique = {x["key"]: x for x in catalog if x["enabled"] and not x["exact_only"]}
    intents = Counter(t for x in unique.values() for t in x["intents"])
    return {**context.stickers.snapshot(), "total": len(catalog), "emotions": dict(intents),
            "allow_proactive": context.visuals.options["allow_proactive"]}


@router.post("/stickers/reload")
async def reload_stickers(context: Ctx) -> dict[str, Any]:
    context.stickers.reload()
    return {"ok": True, **await stickers(context)}


@router.post("/stickers/test")
async def test_sticker(context: Ctx, emotion: str = "calm") -> dict[str, Any]:
    """试抽一张（不会发出去）。"""
    selected = context.visuals.select(intent=emotion, proactive=True)
    path = context.settings.stickers_dir / selected.item["file"] if selected.item else None
    return {"emotion": emotion, "picked": str(path) if path else "", "found": bool(path)}
