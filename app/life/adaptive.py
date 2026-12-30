"""当天变更覆盖层。原日程和发生过的片段保留，读取时得到同一生效视图。"""
from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from datetime import datetime, timedelta
from typing import Any

from app.life.facts import aware


def ensure_schema(db: Any) -> None:
    db.execute("""CREATE TABLE IF NOT EXISTS life_adjustments (
        id INTEGER PRIMARY KEY, operation TEXT UNIQUE NOT NULL,
        date TEXT NOT NULL, phase_id TEXT NOT NULL, start TEXT NOT NULL, end TEXT NOT NULL,
        payload TEXT NOT NULL, source TEXT NOT NULL, quote TEXT NOT NULL,
        recorded_at TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'active')""")


def without_draft(phase):
    return {k: v for k, v in phase.items() if k not in {
        "director_detail", "micro_hook", "photo_worthy", "category", "continues_event_id",
        "highlight", "photo_cue", "episode_id", "episode_update",
    }}


def model_view(plan: dict | None, now: datetime) -> dict | None:
    if plan is None:
        return None
    # 所有预抽取结果均只是候选。已发生的经历从生活事件中读取。
    result = deepcopy(plan)
    result.pop("day_theme", None)
    result["phases"] = [{key: value for key, value in without_draft(phase).items()
                         if key not in {"result_text", "experience", "mood_label", "mood_text", "adjustment"}}
                        for phase in result["phases"]]
    result["as_of"] = now.isoformat()
    return result

def effective(db: Any, plan: dict | None) -> dict | None:
    if not plan:
        return plan
    ensure_schema(db)
    result = deepcopy(plan)
    rows = db.query("SELECT * FROM life_adjustments WHERE date=? AND status='active' ORDER BY id", (plan["date"],))
    bookings = [r for r in rows if r["source"].startswith("agreement:")]
    for row in rows:
        start, end = row["start"][11:16], row["end"][11:16]
        if row["end"][:10] > plan["date"]:
            end = "24:00"
        personal = row["source"].startswith("interest:")
        interrupted = False
        if personal:
            # A confirmed shared plan preempts the rest of a voluntary slot. Keep the original
            # layer intact so cancelling a future booking can still restore it.
            cut = min((b["start"] for b in bookings if b["id"] > row["id"]
                       and b["start"] < row["end"] and b["end"] > row["start"]), default=None)
            if cut:
                if cut <= row["start"]:
                    continue
                end, interrupted = cut[11:16], True
        phases = []
        for phase in result["phases"]:
            if phase["end"] <= start or phase["start"] >= end:
                phases.append(phase)
                continue
            if phase["start"] < start:
                phases.append({**without_draft(phase), "end": start, "interrupted": True, "experience": "",
                               "result_text": "原活动在此调整，未确认原定结果", "mood_label": "", "mood_text": ""})
            if phase["end"] > end:
                resumed = without_draft(phase)
                phases.append({**resumed, "start": end, "phase_id": phase["phase_id"] + "_resume_" + str(row["id"]),
                               "custom_outcome": True, "experience": "",
                               "result_text": "活动经过调整，后续实际结果尚未确认", "mood_label": "", "mood_text": ""})
        payload = json.loads(row["payload"])
        adjustment = {"id": row["id"]}
        if personal:
            adjustment["personal"] = True
            for key in ("goal_revision", "reading_id"):
                if key in payload:
                    adjustment[key] = payload[key]
        phases.append({"phase_id": "adjust_" + str(row["id"]), "start": start, "end": end,
                       "event": payload["activity"], "label": "",
                       **{k: payload[k] for k in ("is_free", "reply_delay_mult") if k in payload},
                       "location": payload["location"], "custom_outcome": True,
                       "result_text": "这段安排的时间已结束，实际结果尚未确认",
                       **({"interrupted": True} if interrupted else {}),
                       "adjustment": adjustment,
                       "mood_label": "", "mood_text": ""})
        result["phases"] = sorted(phases, key=lambda item: item["start"])
    return result


def change(stack: Any, value: Any, *, source: str, source_text: str, now: datetime,
           conversation: str, goal_revision: int | None = None, reading_id: int | None = None) -> dict:
    from app.life.templates import get_plan, plan_revision, template_slot

    zone = str(getattr(getattr(stack, "settings", None), "timezone", "Asia/Shanghai"))
    now = aware(now, zone)
    start, end = datetime.fromisoformat(value.start), datetime.fromisoformat(value.end)
    if start.tzinfo is None or end.tzinfo is None:
        raise ValueError("日程调整必须带时区")
    start, end = aware(start, zone), aware(end, zone)
    if start < now or end <= start or end > now + timedelta(days=2):
        raise ValueError("只能调整此刻以后的两天内日程")
    if end.date() != start.date() and (end.hour or end.minute or end.second):
        raise ValueError("跨午夜请拆成两段，前段可到次日零点")
    if value.quote and (not source_text or value.quote not in source_text):
        raise ValueError("约定依据必须是本轮用户原话")
    if value.shared:
        if not getattr(stack.settings, "life_appointments_enabled", True):
            raise ValueError("共同约定自动调整日程已关闭")
        import re
        if not value.quote:
            raise ValueError("共同安排必须引用用户依据；不能自行决定用户赴约")
        if re.search("要不要|想不想|能不能|可不可以|愿不愿|有空吗|[?？]|如果|假如|不去了|取消|再说|不一定|没答应|别安排", source_text):
            raise ValueError("共同安排还在商量，不能把询问或反悔当成确认")
        if re.fullmatch(r"[嗯好行的呀啊吧可以。！…\s]+", value.quote):
            from app.companion.invitations import recent
            offers = [r for r in recent(stack, conversation, now)
                      if r["sender"] == "assistant" and r["status"] == "待回应"]
            if len(offers) != 1 or re.search("还是|或者", offers[0]["quote"]):
                raise ValueError("简短回应没有唯一对应的邀请，请先确认")
    check = None
    if value.check_at:
        check = datetime.fromisoformat(value.check_at)
        if check.tzinfo is None or not now < check < end:
            raise ValueError("重新考虑时间必须带时区，在现在之后且本段结束之前")
    payload = value.model_dump()
    if source.startswith("interest:"):
        if goal_revision is not None:
            payload["goal_revision"] = goal_revision
        elif reading_id is not None:
            payload["reading_id"] = reading_id
    operation = hashlib.sha256((source + json.dumps(payload, sort_keys=True, ensure_ascii=False)).encode()).hexdigest()
    ensure_schema(stack.db)
    with stack.db.write():
        existing = stack.db.query_one("SELECT id FROM life_adjustments WHERE operation=?", (operation,))
        if existing:
            return {"id": existing["id"], "replayed": True}
        from app.life.timeline import effective_day, resolve
        def read_day():
            if hasattr(stack, "role_snapshot"):
                if not getattr(stack.settings, "life_schedule_enabled", True):
                    return None
                return resolve(stack.db, stack.world_id, start, stack.settings)[1]
            return effective_day(stack.db, get_plan(stack.db, stack.world_id, start.date()), zone)

        plan = read_day()
        if not plan or plan_revision(plan) != value.expected_revision:
            raise ValueError("日程版本已变化，请 current_life 重读")
        target = next((p for p in plan["phases"] if p["phase_id"] == value.phase_id), None)
        if not target:
            raise ValueError("目标阶段不存在")
        finish = "24:00" if end.date() > start.date() else end.strftime("%H:%M")
        if not target["start"] <= start.strftime("%H:%M") < target["end"] or finish > target["end"]:
            raise ValueError("每次只修改一个阶段内的区间，较大调整请拆开")
        if target.get("journey"):
            raise ValueError("同行中请根据共同安排调整，不能让旧日程替代当前位置")
        if not template_slot(target).is_free and "练琴" not in target["event"]:
            raise ValueError("上课、通学等固定责任需要外部变更依据，本工具只调整自由时段")
        # 自主安排也必须参与同一冲突检查。
        own = json.loads(stack.db.get_meta("companion_life_plan") or "{}").get("phases", [])
        if any(aware(datetime.fromisoformat(p["start"]), zone) < end and
               aware(datetime.fromisoformat(p["end"]), zone) > start for p in own):
            raise ValueError("该时段已有自主安排，请先修改原自主安排")
        cursor = stack.db.execute(
            "INSERT INTO life_adjustments(operation,date,phase_id,start,end,payload,source,quote,recorded_at) VALUES(?,?,?,?,?,?,?,?,?)",
            (operation, start.date().isoformat(), value.phase_id, start.isoformat(), end.isoformat(),
             json.dumps(payload, ensure_ascii=False), source, value.quote, now.isoformat()))
        identity = cursor.lastrowid
        # 改期会替换旧检查机会；重启后不能补发已经过时的催问。
        if value.phase_id.startswith("adjust_"):
            old_id = value.phase_id.removeprefix("adjust_")
            stack.db.execute("UPDATE companion_tasks SET status='done' WHERE operation_id=?",
                             ("adaptive:" + old_id,))
        if check:
            stack.db.execute("INSERT INTO companion_tasks(world_id,operation_id,reason,at,status,created_at)"
                             " VALUES(?,?,?,?,'pending',?)",
                             (stack.world_id, "adaptive:" + str(identity),
                              f"重新考虑日程调整 {identity}：{value.activity}。原因：{value.reason}。只知道未收到消息，勿推断他已到达或故意失约。",
                              check.timestamp(), now.isoformat()))
        stack.db.bump_revision()
        updated = read_day()
        return {"id": identity, "effective": model_view(updated, now), "revision": plan_revision(updated),
                "note": "共同活动只记录安排，用户是否到达或完成仍以对话为准"}


def set_current_activity(stack, activity, now):
    """把后台的即时活动修改记入当前时段；下一个时段照常生效。调用方持有写事务。"""
    import uuid

    from app.life.timeline import capture, resolve

    role = capture(stack, now)
    if not role.phase or activity == role.character.activity:
        return activity
    start = role.now.replace(second=0, microsecond=0)
    hour, minute = map(int, role.phase["end"].split(":"))
    end = start.replace(hour=0, minute=0) + timedelta(hours=hour, minutes=minute)
    at = start.isoformat()
    ensure_schema(stack.db)
    stack.db.execute("UPDATE life_adjustments SET end=?,status=CASE WHEN start>=? THEN 'cancelled' ELSE status END"
                     " WHERE date=? AND source='admin_activity' AND status='active' AND start<=? AND end>?",
                     (at, at, start.date().isoformat(), at, at))
    if activity.strip():
        payload = {"activity": activity, "start": at, "end": end.isoformat(), "location": role.slot.location,
                   "is_free": role.slot.is_free, "reply_delay_mult": role.slot.reply_delay_mult, "reason": "手动更新当前活动"}
        stack.db.execute("INSERT INTO life_adjustments(operation,date,phase_id,start,end,payload,source,quote,recorded_at)"
                         " VALUES(?,?,?,?,?,?,'admin_activity','',?)",
                         (uuid.uuid4().hex, start.date().isoformat(), role.phase["phase_id"], at, end.isoformat(),
                          json.dumps(payload, ensure_ascii=False), role.now.isoformat()))
    _, _, _, slot, key = resolve(stack.db, stack.world_id, now, stack.settings)
    stack.state.sync_schedule(slot, slot_key=key, now=role.now)
    return slot.activity


def can_shift(role):
    phase = role.phase or {}
    return (bool(phase) and not any(phase.get(k) for k in ("journey", "adjustment", "autonomous"))
            and (role.availability in {"free", "break"} or "练琴" in phase["event"])
            and not (role.plan or {}).get("edited_at")
            and role.scene.get("scene_source") != "web"
            and role.scene.get("presence") != "together")


def shift(stack, role, now, decision):
    """A voluntary activity can only use time still available here, never move the user."""
    import re

    from app.companion.capabilities import LifeChange
    from app.life.templates import plan_revision

    activity, minutes = decision.get("activity"), decision.get("minutes")
    if (not getattr(stack.settings, "autonomy_activity_enabled", True)
            or not can_shift(role) or type(minutes) is not int or minutes <= 0):
        raise ValueError("当前没有可用的活动时段")
    from app.life.arrangements import classify_arrangement
    from app.life.director import _private_text
    if (not isinstance(activity, str) or not activity.strip() or len(activity) > 50
            or _private_text(activity, [])
            or classify_arrangement(activity) == "tool"
            or re.search(r"出门|出发|前往|离开|去往|回家|一起|同处|和他|陪他|见面|上课|排练|请假|发给|买到|查到|已经|完成了|[。！？\n]", activity)):
        raise ValueError("只能决定当前地点自己的活动，不能代替工具执行或预写结果")
    start = now.replace(second=0, microsecond=0)
    if start < now:
        start += timedelta(minutes=1)
    hour, minute = map(int, role.phase["end"].split(":"))
    limit = now.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(hours=hour, minutes=minute)
    end = min(start + timedelta(minutes=min(1440, minutes)), limit)
    if end <= start:
        raise ValueError("时段已经结束")
    value = LifeChange(phase_id=role.phase["phase_id"], expected_revision=plan_revision(role.plan),
                       start=start.isoformat(), end=end.isoformat(), activity=activity.strip(),
                       location=role.character.location, reason=decision.get("reason") or "想换件事做")
    result = change(stack, value, source="interest:" + role.key, source_text="", now=now, conversation="",
                    goal_revision=decision.get("goal_revision"), reading_id=decision.get("reading_id"))
    result["until"] = end
    return result
