"""角色活动的生效区间：固定责任与已确认调整优先，自主安排只填空。"""
from __future__ import annotations

import asyncio
import hashlib
import json
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta

from app.life import shared
from app.life.adaptive import without_draft
from app.life.facts import aware
from app.life.locations import area, phase_location, phase_status
from app.life.schedule import ScheduleSlot, load_schedule
from app.life.templates import current_phase, get_plan, phase_availability, plan_revision, template_slot
from app.life.time import local_time


def _minute(value):
    hour, minute = map(int, value.split(":"))
    return hour * 60 + minute


def _label(value):
    return f"{value // 60:02}:{value % 60:02}"


def own_intervals(db, day, zone):
    anchor = datetime.fromisoformat(str(day))
    entries = json.loads(db.get_meta("companion_life_plan") or "{}").get("phases", [])
    for item in entries:
        start = local_time(datetime.fromisoformat(item["start"]), zone)
        end = local_time(datetime.fromisoformat(item["end"]), zone)
        left = max(0, int((start - anchor).total_seconds() // 60))
        right = min(1440, int((end - anchor).total_seconds() // 60))
        if left < right:
            yield left, right, item


def effective_day(db, plan, zone="Asia/Shanghai", *, autonomous=True):
    from app.life.journey import overlay
    result = _with_local_activities(db, plan, zone, autonomous=autonomous)
    return overlay(db, result, zone)


def _with_local_activities(db, plan, zone, *, autonomous):
    if not plan or not autonomous:
        return plan
    intervals = list(own_intervals(db, plan["date"], zone))
    if not intervals:
        return plan
    phases = []
    for base in plan["phases"]:
        start, end = _minute(base["start"]), _minute(base["end"])
        overlaps = [(max(start, left), min(end, right), item) for left, right, item in intervals
                    if left < end and start < right and phase_availability(base)[0] and not base.get("adjustment")]
        if not overlaps:
            phases.append(base)
            continue
        cursor = start
        def remainder(left, right, phase=base, original_start=start):
            return {**without_draft(phase), "start": _label(left), "end": _label(right),
                    "phase_id": phase["phase_id"] if left == original_start else f"{phase['phase_id']}_resume_{left}",
                    "interrupted": True, "experience": "", "result_text": "活动时段经过调整，具体结果未确认",
                    "mood_label": "", "mood_text": ""}
        for left, right, item in sorted(overlaps, key=lambda row: row[0]):
            left = max(cursor, left)
            if right <= left:
                continue
            if cursor < left:
                phases.append(remainder(cursor, left))
            key = hashlib.sha256(f"{item['start']}|{item['activity']}".encode()).hexdigest()[:16]
            phases.append({"phase_id": f"own_{key}_{left}", "start": _label(left), "end": _label(right),
                           "event": item["activity"], "location": item["location"], "autonomous": True,
                           "is_free": True, "reply_delay_mult": phase_availability(base)[1],
                           "result_text": "这一段活动告一段落，具体进展尚未记录"})
            cursor = right
        if cursor < end:
            phases.append(remainder(cursor, end))
    return {**plan, "phases": phases}


@dataclass(frozen=True)
class RoleSnapshot:
    now: datetime
    plan: dict | None
    phase: dict | None
    slot: ScheduleSlot
    key: str
    character: object
    scene: dict
    tone: str
    event_cursor: int
    availability: str
    role_update: dict
    pace: dict = field(default_factory=dict)

    def public(self):
        return {**({"shared": self.scene["shared"]} if self.scene.get("shared") else {}),
                "proximity": self.scene.get("proximity", ""), "outward": self.scene.get("outward", ""),
                "rest": self.scene.get("rest", {}), "as_of": self.now.isoformat(), "pace": self.pace, "phase_key": self.key,
                "plan_revision": plan_revision(self.plan), "event_cursor": self.event_cursor, "tone": self.tone, "activity": self.character.activity,
                "location": self.character.location,
                "scene": self.scene["scene"], "scene_source": self.scene.get("scene_source"),
                "presence": self.scene["presence"], "co_location": self.scene["co_location"],
                **({"journey_revision": self.phase["journey"]} if (self.phase or {}).get("journey") else {}),
                "availability": self.availability,
                "mood_baseline": self.character.mood_baseline,
                "relationship_score": self.character.relationship_score,
                "is_free": self.character.is_free,
                "mood": self.character.mood_text()}


def resolve(db, world_id, at, settings, schedule=None):
    zone = str(getattr(settings, "timezone", "Asia/Shanghai"))
    now = aware(at, zone)
    enabled = getattr(settings, "life_schedule_enabled", True)
    templates = enabled and getattr(settings, "life_schedule_templates_enabled", False)
    base = get_plan(db, world_id, now.date()) if templates else None
    schedule = schedule or load_schedule(db.path.parent, create=False)
    # Template gaps and the routine-only path must not reintroduce classes on a school break.
    if enabled:
        from app.life.school import label
        school_day = (base or {}).get("conditions", {}).get("school")
        if school_day is None:
            school_day = label(db, now.date())
        if school_day and hasattr(schedule, "weekend"):
            ordinary = schedule.weekday if school_day in {"返校", "考试"} else schedule.weekend
            schedule = replace(schedule, weekday=ordinary, weekend=ordinary, overrides={})
    phases = list(base["phases"]) if base else []
    points = {0, 1440}
    for phase in phases:
        points.update((_minute(phase["start"]), _minute(phase["end"])))
    for slot in schedule.slots_for(now):
        points.update((slot.start.hour * 60 + slot.start.minute, slot.end.hour * 60 + slot.end.minute))
    bounds = sorted(points)
    for start, end in zip(bounds, bounds[1:], strict=False):
        instant = now.replace(hour=start // 60, minute=start % 60)
        if base and current_phase(base, instant):
            continue
        slot = schedule.current(instant)
        entry = {"phase_id": f"routine_{start}", "start": _label(start), "end": _label(end),
                 "event": slot.activity, "location": slot.location, "is_free": slot.is_free,
                 "reply_delay_mult": slot.reply_delay_mult, "result_generic": True,
                 "result_text": "时段结束，具体进展未记录"}
        if phases and phases[-1].get("phase_id", "").startswith("routine_") and phases[-1]["end"] == entry["start"] and all(
                phases[-1].get(k) == entry[k] for k in ("event", "location", "is_free", "reply_delay_mult")):
            phases[-1] = {**phases[-1], "end": entry["end"]}
        else:
            phases.append(entry)
    base = {**(base or {"date": now.date().isoformat(), "template_id": "routine"}),
            "phases": sorted(phases, key=lambda row: row["start"])}
    if enabled and base.get("template_id") == "routine":
        from app.life.adaptive import effective
        base = effective(db, base)
    plan = effective_day(db, base, zone, autonomous=enabled and getattr(settings, "companion_enabled", False))
    phase = current_phase(plan, now)
    slot = template_slot(phase)
    activity = phase["event"]
    if slot.is_free and not plan.get("edited_at"):
        from app.life.pace import broad_activity
        activity = broad_activity(phase)
        if activity != phase["event"]:
            slot = replace(slot, activity=activity)
    key = f"template:{now:%Y-%m-%d}:{plan['template_id']}:{phase['phase_id']}:{activity}"
    key += f":{slot.location}:{int(slot.is_free)}:{slot.reply_delay_mult}:{phase['end']}"
    if plan["template_id"] == "routine":
        key += f":{slot.start:%H%M}"
    return now, plan, phase, slot, key


def _boundaries(stack, start, now, plan, settings, schedule):
    day = start.date()
    while day <= now.date():
        daily = plan if day == now.date() else resolve(
            stack.db, stack.world_id, datetime.combine(day, now.timetz()), settings, schedule,
        )[1]
        midnight = datetime.combine(day, datetime.min.time(), tzinfo=now.tzinfo)
        for phase in daily["phases"]:
            at = midnight + timedelta(minutes=_minute(phase["start"]))
            if start < at <= now:
                place = phase_location(phase, daily["template_id"])
                if (not phase.get("journey") and not phase.get("adjustment")
                        and (shared.required(phase) or area(place) in ("transit","home"))):
                    yield at, place if area(place)!="home" else ""
        day += timedelta(days=1)


def capture(stack, at, *, schedule=None, settings=None, persist=False, resolved=None):
    from app.companion.state import ROLE_UPDATE_KEY, resolve_scene

    settings = settings or stack.settings
    schedule = schedule or load_schedule(stack.db.path.parent, create=False)
    now, plan, phase, slot, key = resolved or resolve(stack.db, stack.world_id, at, settings, schedule)
    state = stack.state.get() if persist else stack.state.at(now)
    enabled = getattr(settings, "life_schedule_enabled", True)
    if enabled and state.slot_key != key:
        if persist:
            state = stack.state.sync_schedule(slot, slot_key=key, now=now)
        else:
            state = replace(state, activity=slot.activity, location=slot.location, is_free=slot.is_free,
                            reply_delay_mult=slot.reply_delay_mult, slot_key=key)
    elif not enabled or state.activity:
        slot = replace(slot, activity=state.activity, location=state.location, is_free=state.is_free,
                       reply_delay_mult=state.reply_delay_mult)
    if not enabled:
        plan, phase, key = None, None, "manual"
    availability = phase_status({**(phase or {}), "event": state.activity, "location": state.location}, state.is_free)
    if (phase or {}).get("sleeping"):
        availability = "sleeping"
    if availability == "sleeping":
        state = replace(state, is_free=False)
    role_update = json.loads(stack.db.get_meta(ROLE_UPDATE_KEY) or "{}")
    if role_update.get("key") != key or role_update.get("at", "") > now.isoformat():
        role_update = {}
    night = getattr(getattr(stack, "clock", None), "night", None)
    rest = night.status(now) if night else {}
    scene = resolve_scene(
        stack, now, key, state.location,
        lambda start: _boundaries(stack, start, now, plan, settings, schedule) if enabled else (),
        persist=persist, must_leave=bool(phase and not phase.get("adjustment")
                                       and (shared.required(phase) or area(state.location)=="transit")),
    )
    if (phase or {}).get("journey") and scene.get("scene_source") != "web":
        presence = "together" if phase["together"] else "remote"
        scene.update(scene=presence, presence=presence, scene_source="journey",
                     co_location=phase["location"] if phase["together"] else "",
                     scene_note="", binding={"active": phase["together"]})
        role_update = {}
    if role_update:
        availability = role_update["availability"]
        state = replace(state, activity=role_update["activity"], location=role_update["location"],
                        is_free=availability in ("break", "free"))
    if scene["presence"] == "together" or scene.get("scene_source") == "web":
        state = replace(state, location=scene.get("co_location") or scene.get("location") or state.location)
    if scene.get("scene_source") == "web" and scene.get("activity"):
        state = replace(state, activity=scene["activity"])
    if rest.get("asleep"):
        availability = "sleeping"
        state = replace(state, activity="睡眠", is_free=False)
    elif rest.get("extended"):
        availability = "free"
        state = replace(state, activity=rest["activity"] or "睡前休息", is_free=True,
                        location=scene.get("co_location") or rest["place"] or state.location)
    elif (night and availability == "sleeping" and not (phase or {}).get("journey")
          and not role_update and not any(t in state.activity for t in ("午睡", "睡午觉"))):
        availability = "free"
        state = replace(state, activity="休息", is_free=True)
    scene["rest"] = rest
    if plan and getattr(settings, "life_appointments_enabled", False):
        scene["shared"] = shared.project(stack, now, plan, phase, scene)
        if (activity := scene["shared"].get("activity")) and availability != "sleeping" and not role_update:
            state = replace(state, activity=activity)
    if scene["presence"] == "together" and area(state.location)=="home":
        from app.life.locations import same_place
        user = scene.get("user_position") or {}
        room = user.get("location", "")
        if (slot.location in ("卧室","厨房","餐厅","阳台","客厅","自己的房间")
                and not scene.get("locked") and not role_update and (scene.get("binding") or {}).get("phase")!=key):
            room = room or scene["co_location"]
            state = replace(state,location=slot.location)
            scene["co_location"] = state.location
        if (room and area(room)=="home" and not same_place(room,state.location)
                and scene.get("proximity") != "暂时离开视野"):
            scene["proximity"]="同一住所，可能不同室。不可直接看见对方，用户最后在"+room
        elif (not scene.get("locked") and (user.get("at") or (scene.get("binding") or {}).get("started_at",""))[:10] < now.date().isoformat()
              and scene.get("proximity") != "暂时离开视野"):
            scene["proximity"]="共同住所" if scene.get("shared_home") else "上次同处，隔夜后尚未确认是否同室"
    slot = replace(slot, activity=state.activity, location=state.location, is_free=state.is_free)
    scene = {k: v for k, v in scene.items() if k not in {"history", "scene_quote", "daily_plan", "activity", "activity_location", "phase_key"}}
    scene.update(activity=state.activity, location=state.location, activity_location=state.location,
                 phase_key=key, availability=availability)
    from app.life.receipts import outward_tone
    cursor = int(stack.db.scalar("SELECT COALESCE(MAX(id),0) FROM life_events") or 0)
    from app.life.pace import snapshot
    pace = snapshot(stack, settings, now, plan, phase, availability, persist=persist)
    result = RoleSnapshot(now, plan, phase, slot, key, state, scene, outward_tone(stack.db, now), cursor,
                          availability, role_update, pace)
    if scene.get("presence") == "together":
        from app.companion.encounter import outward
        scene["outward"] = outward(stack, result)
    return result


def settle(stack, at, *, schedule=None, settings=None, record_events=True, resolved=None):
    """同步时钟阶段与同处绑定，并补记已经跨过的日程边界。"""
    from app.life.transitions import sync

    settings = settings or stack.settings
    schedule = schedule or load_schedule(stack.db.path.parent, create=False)
    resolved = resolved or resolve(stack.db, stack.world_id, at, settings, schedule)
    now, plan, _, _, key = resolved
    events = 0
    with stack.db.write():
        stack.state.decay_emotion(now=now)
        if record_events and getattr(settings, "life_schedule_enabled", True):
            marker = "life:last_settled_phase"
            previous = stack.db.get_meta(marker) or ""
            if previous != key:
                since = previous.split(":")[1] if previous.startswith("template:") else (now.date() - timedelta(days=1)).isoformat()
                past = stack.db.query("SELECT date FROM life_day_plans WHERE world_id='default' AND date>=? AND date<?"
                                      " ORDER BY date", (since, now.date().isoformat()))
                for day in past:
                    when = datetime.fromisoformat(day["date"]).replace(tzinfo=now.tzinfo)
                    earlier = resolve(stack.db, stack.world_id, when, settings, schedule)[1]
                    events += sync(stack, earlier, now, resolved=True, settings=settings)
                events += sync(stack, plan, now, resolved=True, settings=settings)
                if since <= now.date().isoformat():
                    stack.db.set_meta(marker, key)
        role = capture(stack, now, schedule=schedule, settings=settings, persist=True, resolved=resolved)
    return role, events

_active = ContextVar("role_decision", default=None)


def _task():
    try:
        return asyncio.current_task()
    except RuntimeError:
        return None


def decision_notes(stack):
    """当前决策内部共用的选择，离开决策即丢弃。"""
    binding = _active.get()
    return binding[3] if binding and binding[0] is stack and binding[2] is _task() else {}


def current(stack, at=None):
    binding = _active.get()
    if binding is not None and binding[0] is stack and binding[2] is _task():
        return binding[1]
    return capture(stack, at or stack.clock.now())


@contextmanager
def decision(stack, at):
    if stack is None or not hasattr(stack, "role_snapshot"):
        yield
        return
    binding = _active.get()
    task = _task()
    if binding is not None and binding[0] is stack and binding[2] is task:
        yield
        return
    token = _active.set((stack, settle(stack, at)[0], task, {}))
    try:
        yield
    finally:
        _active.reset(token)


def refresh(stack, at):
    binding = _active.get()
    if binding is not None and binding[0] is stack and binding[2] is _task():
        _active.set((stack, capture(stack, at), _task(), binding[3]))


def confirmed_details(db, world_id, now, since):
    """Group by occurrence date, even if a post or answer was sent days later."""
    grouped = {}
    for row in db.query(
        """SELECT note,json_extract(details_json,'$.phase_id') AS pid,
           COALESCE(json_extract(details_json,'$.schedule_date'),substr(at,1,10)) AS day
           FROM life_events WHERE kind IN ('life_detail','meal_detail') AND at<=?
           AND json_extract(details_json,'$.world_id')=? AND day BETWEEN ? AND ? ORDER BY id""",
        (now.isoformat(), world_id, since, now.date().isoformat()),
    ):
        notes = grouped.setdefault((row["day"], row["pid"]), [])
        if row["note"] not in notes:
            notes.append(row["note"])
    return grouped


def life_outline(stack, role):
    if not role.plan:
        return ""
    now, plan = role.now, role.plan
    day = plan["date"]
    since = (now.date() - timedelta(days=6)).isoformat()
    notes = confirmed_details(stack.db, stack.world_id, now, since)
    results = {row["event_key"]: row["note"] for row in stack.db.query(
        "SELECT event_key,note FROM life_events WHERE kind='personal_moment' AND at<=? "
        "AND json_extract(details_json,'$.world_id')=? AND json_extract(details_json,'$.schedule_date')=?",
        (now.isoformat(), stack.world_id, day))}
    lines = []
    for phase in plan["phases"]:
        if phase["start"] > now.strftime("%H:%M") or phase.get("interrupted"):
            continue
        pid = phase["phase_id"]
        ended = phase["end"] <= now.strftime("%H:%M")
        key = f"schedule:{day}:{plan['template_id']}:{pid}:director"
        # Never leak the proposed outcome, photo or upcoming beat from the plan.
        fact = results.get(key) if ended else None
        place = phase_location(phase, plan["template_id"]) if ended else role.character.location
        activity = phase["event"] if ended else role.character.activity
        line = f"{pid} {phase['start']}–{phase['end']} {'已结束' if ended else '进行中'} {place} {fact or activity}"
        if details := notes.pop((day, pid), []):
            line += "（已确认：" + "；".join(details) + "）"
        lines.append(line)
    recent = stack.db.query(
        """SELECT note,json_extract(details_json,'$.schedule_date') AS day,
           json_extract(details_json,'$.phase_id') AS pid FROM life_events
           WHERE kind='personal_moment' AND json_extract(details_json,'$.world_id')=?
           AND json_extract(details_json,'$.highlight')=1 AND day>=? AND day<? AND at<=?
           ORDER BY at DESC LIMIT 4""", (stack.world_id, since, day, now.isoformat()))
    for row in reversed(recent):
        key = (row["day"], row["pid"])
        notes.setdefault(key, []).insert(0, row["note"])
    earlier = [f"{date}/{pid} 已确认：" + "；".join(items) for (date, pid), items in notes.items() if pid]
    return "\n".join(lines + earlier[-8:])


def phase_rows(db, plan, now, world_id="default"):
    if not plan:
        return []
    details = confirmed_details(db, world_id, now, plan["date"])
    prefix = f"schedule:{plan['date']}:{plan['template_id']}:"
    evidence = {row["event_key"]: row["note"] for row in db.query(
        "SELECT event_key,note FROM life_events WHERE substr(event_key,1,?)=?",
        (len(prefix), prefix))}
    day = now.date().isoformat()
    minute = now.strftime("%H:%M")
    rows = []
    for phase in plan["phases"]:
        key = prefix + phase["phase_id"]
        ended = evidence.get(key + ":ended", "")
        status = ("已结束" if ended else "尚未开始" if day < plan["date"] or day == plan["date"] and minute < phase["start"]
                  else "进行中" if day == plan["date"] and minute < phase["end"] else "等待结算")
        if phase.get("journey") and status == "等待结算":
            status = "已结束"
        stage = ("future" if status == "尚未开始" else "current" if status == "进行中" else "frozen")
        place = phase_location(phase, plan["template_id"])
        if phase.get("interrupted"):
            phase = without_draft(phase)
        rows.append({"highlight": bool(phase.get("highlight")), "photo_cue": phase.get("photo_cue") or "",
                     "episode_id": phase.get("episode_id") or "",
                     "expanded_details": details.get((plan["date"], phase["phase_id"]), []) if stage != "future" else [],
                     "phase_id": phase["phase_id"], "id": phase["phase_id"],
                     "title": phase.get("label") or phase["event"], "activity": phase["event"],
                     "event": phase["event"], "start": phase["start"],
                     "end": phase["end"], "status": status, "outcome": ended,
                     "feeling": evidence.get(key + ":feeling", ""), "stage": stage,
                     "location": {"name": place, "area": area(place)},
                     "availability": phase.get("availability") or phase_status(phase, phase_availability(phase)[0]),
                     "detail": phase.get("director_detail") or phase.get("experience") or "",
                     "micro_hook": phase.get("micro_hook") or "", "photo_worthy": phase.get("photo_worthy"),
                     "director_drafted": bool(phase.get("director_detail"))})
    return rows
