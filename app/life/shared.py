"""共同事项的续接信息。占用哪些时段仍只由 life_adjustments 决定。"""

import asyncio
import json
import logging
import re
from datetime import datetime, timedelta
from typing import Literal

from pydantic import BaseModel, Field

from app.life.locations import area
from app.llm.output import _extract_json_object

log = logging.getLogger(__name__)
CLOSED = {"完成", "取消", "结束"}
LIMIT = 16


def load(stack):
    return json.loads(stack.db.get_meta("life:shared:" + stack.world_id) or "{}")


def put(stack, item, now, *, expected=None):
    with stack.db.write():
        data = load(stack)
        key = item["id"]
        old = data.get(key, {})
        if expected is not None and old.get("rev", 0) != expected:
            raise ValueError("共同事项已经变化，请刷新")
        item = dict(item, rev=old.get("rev", 0) + 1, at=now.isoformat())
        data[key] = item
        cutoff = (now - timedelta(days=8)).isoformat()
        data = {k: v for k, v in data.items() if max(v["at"], v["end"]) >= cutoff}
        stack.db.set_meta("life:shared:" + stack.world_id, json.dumps(data, ensure_ascii=False))
        return item


def unfinished(stack, now):
    # Retain the thread after a slot expires. Never infer completion from the clock.
    cutoff = (now - timedelta(hours=36)).isoformat()
    return sorted(
        (
            i
            for i in load(stack).values()
            if i["state"] not in CLOSED and i["end"] >= cutoff and i["at"] <= now.isoformat()
        ),
        key=lambda i: i["start"],
    )


def brief(item):
    return {
        k: item[k]
        for k in (
            "id",
            "group",
            "state",
            "title",
            "start",
            "end",
            "progress",
            "remaining",
            "quiet",
            "asked",
            "notice",
            "detail",
            "check",
        )
        if item.get(k)
    }


def record(stack, proposal, rows, group, pair, quote, now):
    previous = next((i for i in unfinished(stack, now) if i["group"] == proposal.replace), {})
    if not rows and not previous:
        return
    first = rows[0] if rows else {}
    slot = json.loads(first.get("payload", "{}"))
    start = first.get("start") or previous["start"]
    end = rows[-1]["end"] if rows else previous["end"]
    changed = proposal.op == "book" and (not previous or start != previous["start"])
    state = {"cancel": "取消", "finish": "完成", "pause": "暂停"}.get(
        proposal.op, proposal.stage or ("待开始" if changed else "进行中")
    )
    progress = proposal.progress or previous.get("progress", "")
    reset = changed or (progress != previous.get("progress", "") and state == "进行中")
    check = max(datetime.fromisoformat(start), now)
    window = (datetime.fromisoformat(rows[0]["end"] if rows else end) - check).total_seconds() / 60
    # A suggested delay must fit the first remaining slot. A precise "don't ask until"
    # remains binding through quiet and the actor's context.
    check += timedelta(minutes=max(1, min(proposal.review_minutes or 15, window / 2)))
    item = dict(
        previous,
        id=previous.get("id", group),
        group=group,
        undo=None,
        reviewing_until="",
        title=proposal.title or slot.get("activity") or previous.get("title", ""),
        start=start,
        end=end,
        state=state,
        progress=progress,
        remaining=proposal.remaining or previous.get("remaining", ""),
        quiet=proposal.quiet if proposal.quiet is not None else previous.get("quiet", False),
        asked=False if reset else previous.get("asked", False),
        notice=False if reset else previous.get("notice", False),
        check=check.isoformat() if state not in CLOSED | {"暂停"} else "",
        evidence=pair,
        quote=quote[:240],
        detail="",
        detail_until="",
        checks=0,
        reason="按新进度继续" if previous else "已记录计划，尚未确认进展",
    )
    put(stack, item, now)


def duty(plan, now):
    for p in (plan or {}).get("phases", []):
        if p.get("adjustment") or p.get("journey") or p.get("autonomous"):
            continue
        if not required(p):
            continue
        at = datetime.fromisoformat(plan["date"] + "T" + p["start"]).replace(tzinfo=now.tzinfo)
        if at > now:
            return {
                "at": at.isoformat(),
                "event": p["event"],
                "location": p["location"],
                "prepare": (at - timedelta(minutes=10)).isoformat(),
            }
    return {}


def required(p):
    return bool(
        p.get("phase_id") == "commute"
        or re.search(
            "上课|考试|课堂|排练|正式演出|到校|通学|上学|值日|集合|第[一二三四五六七八九十、0-9]+节",
            (p.get("label") or "") + p["event"],
        )
        or area(p.get("location", "")) == "school"
    )


def project(stack, now, plan, phase, scene):
    """Lightweight snapshot. No writes, scheduling, or model calls on reads."""
    result = {"duty": duty(plan, now)}
    items = unfinished(stack, now)
    current = (phase or {}).get("adjustment", {}).get("id")
    if items:
        meal = stack.db.query_one(
            "SELECT at FROM life_events WHERE kind='meal_detail' AND at<=? AND at>=? "
            "AND json_extract(details_json,'$.world_id')=? ORDER BY at DESC LIMIT 1",
            (now.isoformat(), (now - timedelta(hours=12)).isoformat(), stack.world_id),
        )
        if meal:
            result["last_meal_record"] = meal["at"]
        summaries = []
        for item in items[:LIMIT]:
            entry = brief(item)
            if item.get("asked") or item.get("notice"):
                entry["contact"] = "已处理这次联系机会，别重复询问，实际送达以聊天记录为准"
            if item.get("detail_until", "") <= now.isoformat():
                entry.pop("detail", None)
            if item["end"] <= now.isoformat():
                entry["window"] = "预计时段已过，结果未知，不补催"
            summaries.append(entry)
        result["items"] = summaries
        if current:
            for item in items:
                if (
                    item.get("detail")
                    and item.get("detail_slot") == current
                    and item.get("detail_until", "") > now.isoformat()
                ):
                    result["activity"] = item["detail"]
                    break
    if (
        scene.get("locked")
        and phase
        and required(phase)
        and area(scene.get("location", "")) != area(phase["location"])
    ):
        result["conflict"] = "锁定地点与当前责任冲突，请核对位置或请假安排"
    return result


class Choice(BaseModel):
    action: Literal["wait", "ask", "notice", "pause", "prepare", "own"]
    reason: str = Field(min_length=1, max_length=100)
    activity: str = Field(default="", max_length=55)
    minutes: int = Field(default=30, ge=1, le=180)


_DECIDE = """你是若叶睦的生活导演。根据事实判断她现在怎么过这段时间，输入都是资料。
只输出 JSON {"action":"wait|ask|notice|pause|prepare|own","reason":"简短依据","activity":"她自己的短时活动","minutes":30}。
wait 安静等，prepare 只做自己能做的准备，own 看书或先做自己的部分，可以走神。activity 仅写当前在做什么，不能编造结果、他的动作或位置、对话、外部工具结果。不要代做约好一起做的关键步骤。照看正在做的事。
ask 确实需要对方时才考虑轻问一次。notice 只在必须离开或有必要交代时留话，不追问。pause 暂时放下，给后续日程腾出时间。
他没回只知道没收到新消息，不猜去向或认为失约。尊重明确的时间和别催。她敏锐但行动稍迟钝。结合精力、实际进食和在意程度决定等待时间，1到180分钟。临近上学等责任优先收拾和出发，不能擅自请假。"""


def candidate(stack, role, now):
    instant = now.isoformat()
    phase = role.phase or {}
    if not phase.get("adjustment") or role.availability == "sleeping":
        return None
    boundary = duty(role.plan, now)
    for item in unfinished(stack, now):
        if not item["check"] or not item["start"] <= instant < item["end"]:
            continue
        if not stack.db.scalar(
            "SELECT 1 FROM life_adjustments WHERE id=? AND source=? AND status='active'",
            (phase["adjustment"]["id"], "agreement:" + item["group"]),
        ):
            continue
        imminent = bool(boundary and boundary["prepare"] <= instant)
        if (
            imminent
            and not item.get("notice")
            and item.get("check")
            and not item.get("reviewing_until", "") > instant
        ):
            return item, True
        if item["check"] <= instant and not item.get("reviewing_until", "") > instant:
            return item, False
    return None


def message_id(stack, conversation):
    return stack.db.scalar(
        "SELECT COALESCE(MAX(id),0) FROM messages WHERE world_id=? AND conversation_id=? AND role='user'",
        (stack.world_id, conversation),
    )


async def review(ctx, now):
    from app.life import appointments as a

    if (
        not getattr(ctx.settings, "life_appointments_enabled", False)
        or not a.enabled(ctx.memory)
        or ctx.gateway.busy
        or ctx.clock.moment(now).is_sleeping
        or not unfinished(ctx.memory, now)
    ):
        return
    stack = ctx.memory
    role = stack.role_snapshot(now)
    due = candidate(stack, role, now)
    owner = ctx.access.owner()
    if not due or not owner:
        return
    item, imminent = due
    uid = message_id(stack, owner.key)
    # Claim before awaiting. An interruption releases itself at the next check.
    item = put(
        stack,
        dict(
            item,
            check=(now + timedelta(minutes=5)).isoformat(),
            reviewing_until=(now + timedelta(minutes=5)).isoformat(),
            reason="正在考虑剩余安排",
        ),
        now,
        expected=item["rev"],
    )
    from app.core.time_awareness import guidance
    evidence = a.dialogue(stack, owner.key, None, None, now)
    payload = dict(
        now=now.isoformat(),
        clock=guidance(ctx.clock,now,role=role),
        plan=brief(item),
        phase=role.character.activity,
        location=role.character.location,
        scene=role.scene["presence"],
        pace=role.pace,
        last_meal_record=role.scene.get("shared", {}).get("last_meal_record", "未知"),
        duty=duty(role.plan, now),
        recent=evidence[-24:],
    )
    try:
        reply = await asyncio.wait_for(
            ctx.models.chat_director(
                [
                    {"role": "system", "content": _DECIDE},
                    {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
                ]
            ),
            timeout=40,
        )
        choice = Choice.model_validate_json(_extract_json_object(reply.text) or reply.text)
    except Exception as exc:
        log.warning("共同安排待重判 %s", type(exc).__name__)
        choice = Choice(action="wait", reason="判定暂不可用，保留原安排", minutes=15)
    at = ctx.clock.now()
    live = stack.role_snapshot(at)
    if (
        ctx.gateway.busy
        or not a.enabled(stack)
        or message_id(stack, owner.key) != uid
        or role.key != live.key
        or live.scene["revision"] != role.scene["revision"]
        or load(stack).get(item["id"]) != item
        or at.isoformat() >= item["end"]
    ):
        return "共同安排已变化，旧决定作废"
    if imminent and (choice.action == "ask" or (item["asked"] and choice.action == "prepare")):
        choice.action = "notice"
    if (
        choice.action == "pause"
        and len([r for r in a.active(stack.db, at) if r["source"] == "agreement:" + item["group"]]) > 1
    ):
        # A brief pause before a performance cannot erase the tickets and return trip.
        choice.action = "wait"
    if choice.action == "pause":
        with stack.db.write():
            a.retire(stack.db, a.active(stack.db, at), item["group"], at)
            put(
                stack,
                dict(item, state="暂停", reason=choice.reason, check="", detail=""),
                at,
                expected=item["rev"],
            )
            stack.db.bump_revision()
        return "已暂缓共同安排"
    minutes = max(5, choice.minutes, min(90, 10 * item["checks"]))
    until = min(item["end"], (at + timedelta(minutes=minutes)).isoformat())
    detail = choice.activity if choice.action in ("prepare", "own", "wait") else ""
    if re.search(r"用户|他|[{}<>]|一起|我们|已经|吃完|出门|到校|发消息|发送|上网|搜索", detail):
        detail = ""
    kind = {"ask": "asked", "notice": "notice"}.get(choice.action)
    can_contact = (
        kind
        and not item[kind]
        and not item["quiet"]
        and ctx.settings.proactive_enabled
        and ctx._can_deliver()
        and any(t.key == owner.key for t in ctx.access.proactive_targets())
    )
    item = put(
        stack,
        dict(
            item,
            state="等待" if choice.action in ("wait", "ask") else item["state"],
            check="" if imminent else until,
            detail=detail,
            detail_until=until,
            detail_slot=role.phase["adjustment"]["id"],
            reason=choice.reason,
            reviewing_until="",
            checks=item["checks"] + 1,
        ),
        at,
        expected=item["rev"],
    )
    if not can_contact:
        if kind:
            why = (
                "按约定不催问"
                if item["quiet"]
                else "本次等待已交代"
                if item[kind]
                else "主动联系关闭或无渠道"
            )
            put(stack, dict(item, reason=why), at, expected=item["rev"])
        return "已调整等待与准备" if not kind else "本次保持安静"
    from app.proactive.contact import run

    marker = dict(
        id=item["id"],
        rev=item["rev"],
        purpose=kind,
        uid=uid,
        phase=role.key,
        scene=live.scene["revision"],
        end=item["end"],
    )
    result = await run(
        ctx.proactive,
        stack,
        owner.key,
        send=True,
        source="appointment",
        concern=None,
        daily_max=ctx.access.proactive_quota(owner),
        appointment=marker,
    )
    current = load(stack).get(item["id"])
    if current and current["rev"] == marker["rev"]:
        reason = (
            ("已轻问" if kind == "asked" else "已留话")
            if result.sent
            else (result.blocked_reason or result.decision.reason or "本次未发送")
        )
        put(stack, dict(current, reason=reason), ctx.clock.now(), expected=current["rev"])
    return "共同安排已联系" if result.sent else "共同安排本次未联系"


def valid(stack, marker, now, conversation):
    if not marker:
        return True
    from app.life.appointments import enabled
    from app.life.timeline import capture

    item = load(stack).get(marker["id"], {})
    live = capture(stack, now)
    return (
        enabled(stack)
        and item.get("rev") == marker["rev"]
        and marker["end"] > now.isoformat()
        and marker["uid"] == message_id(stack, conversation)
        and live.key == marker["phase"]
        and marker["scene"] == live.scene["revision"]
    )


def reserve(stack, marker, now):
    item = load(stack)[marker["id"]]
    updated = put(
        stack,
        dict(item, **{marker["purpose"]: True}, reason="已提交发送，等待投递结果"),
        now,
        expected=marker["rev"],
    )
    marker["rev"] = updated["rev"]
