"""Time and exertion estimates from the same effective day as the actor."""
import json
import re
from datetime import datetime, time, timedelta

from app.life.locations import phase_status


def minute(value):
    h, m = map(int, value.split(":"))
    return h * 60 + m


def _key(stack):
    return f"rest:{stack.world_id}"


def _window(settings, now):
    start, end = getattr(settings, "sleep_start", time(0, 30)), getattr(settings, "sleep_end", time(7))
    if start == end:
        return None, None, False
    wake = datetime.combine(now.date(), end, tzinfo=now.tzinfo)
    if wake > now:
        wake -= timedelta(days=1)
    slept = datetime.combine(wake.date(), start, tzinfo=now.tzinfo)
    if slept > wake:
        slept -= timedelta(days=1)
    return slept, wake, now >= slept + timedelta(days=1)


def observe(stack, now, sleeping):
    """Only consecutive observations establish a boundary. Never fill a gap after shutdown."""
    raw = stack.db.get_meta(_key(stack))
    data = json.loads(raw or "{}")
    stamp = int(now.timestamp())
    gap = stamp - data.get("last", 0)
    if gap < 0 or (gap < 120 and data.get("asleep") == sleeping):
        return data
    if gap > 900:
        data.pop("start", None)
    elif data.get("asleep") != sleeping:
        if sleeping:
            data["start"] = stamp
        elif start := data.pop("start", None):
            if 2 * 3600 <= stamp - start <= 16 * 3600:
                data["observed"] = [start, stamp]
    data.update(last=stamp, asleep=sleeping)
    stack.db.set_meta(_key(stack), json.dumps(data))
    return data


def correct(stack, now, start, end):
    with stack.db.write():
        data = json.loads(stack.db.get_meta(_key(stack)) or "{}")
        if not start and not end:
            data.pop("manual", None)
        else:
            if not start or not end or not start.tzinfo or not end.tzinfo or not (
                now - timedelta(hours=36) <= start < end <= now
                and timedelta(minutes=10) <= end - start <= timedelta(hours=16)
                and now - end < timedelta(hours=24)
            ):
                raise ValueError("请填入已结束的睡眠，时长 10 分钟至 16 小时，醒来距今不足一天")
            data["manual"] = [start.timestamp(), end.timestamp()]
        stack.db.set_meta(_key(stack), json.dumps(data))


def _load(plan, minute_now, since):
    load = continuous = 0
    for phase in (plan or {}).get("phases", []):
        left, right = max(since, minute(phase["start"])), min(minute_now, minute(phase["end"]))
        if left >= right:
            continue
        elapsed = right - left
        text = phase.get("event", "")
        if re.search("休息|午睡|小憩|放空|睡觉|吃饭|午餐|晚餐", text):
            continuous = max(0, continuous - 3 * elapsed)
            load = max(0, load - 2 * elapsed)
        elif (phase_status(phase, phase.get("is_free", True)) == "busy"
              or re.search("排练|练琴|上课|考试|合奏|赶路|训练", text)):
            continuous += elapsed
            load += elapsed
        else:
            continuous = max(0, continuous - elapsed)
            load = max(0, load - elapsed // 2)
    return load, continuous


def snapshot(stack, settings, now, plan, phase, availability, *, persist=False):
    start, wake, night = _window(settings, now)
    if getattr(getattr(stack, "clock", None), "night", None):
        night = stack.clock.in_sleep_window(now)
    sleeping = night or availability == "sleeping"
    data = observe(stack, now, sleeping) if persist else json.loads(stack.db.get_meta(_key(stack)) or "{}")
    source = "作息估算" if wake else "未记录"
    for key, name in (("observed", "连续运行记录"), ("manual", "后台校正")):
        if pair := data.get(key):
            a, b = (datetime.fromtimestamp(t, now.tzinfo) for t in pair)
            if b <= now < b + timedelta(hours=24) and (not wake or b.date() >= wake.date()):
                start, wake, source = a, b, name
    slept = int((wake-start).total_seconds() / 60) if wake else None
    awake = int((now-wake).total_seconds() / 60) if wake else None
    pos = now.hour * 60 + now.minute
    load, continuous = _load(plan, pos, max(0, pos-awake) if awake is not None else 0)
    level = "平常"
    if sleeping:
        level = "睡眠时段"
    elif awake is not None and awake < 30:
        level = "刚醒"
    elif (slept is not None and slept < 360) or (awake or 0) >= 960 or continuous >= 150 or load >= 300:
        level = "疲惫"
    elif (slept is not None and slept < 420) or (awake or 0) >= 840 or continuous >= 90 or load >= 180:
        level = "有些累"
    elif slept and slept >= 450 and load < 60:
        level = "精神不错"
    result = dict(energy=level, basis=source, sleep_minutes=slept, awake_minutes=awake,
                  load_minutes=load, continuous_minutes=continuous)
    if phase:
        start_min, end_min = minute(phase["start"]), minute(phase["end"])
        elapsed, left = max(0, pos-start_min), max(0, end_min-pos)
        stage = "刚开始" if elapsed < 8 else "接近结束" if left <= 10 else "进行中"
        if elapsed >= 40 and left > 10:
            stage = "已过一阵"
        result.update(elapsed=elapsed, left=left, stage=stage)
    return result


def checkpoint(role):
    """At most one voluntary review in an uninterrupted long flexible phase."""
    from app.life.adaptive import can_shift

    pace = getattr(role, "pace", {}) or {}
    if (pace.get("energy") == "睡眠时段" or pace.get("elapsed", 0) < 45 or pace.get("left", 0) < 20
            or pace["elapsed"] + pace["left"] < 90 or not can_shift(role)
            or "_resume_" in role.phase["phase_id"] or role.phase.get("interrupted")):
        return ""
    return role.key


def broad_activity(phase):
    event = phase["event"]
    if (minute(phase["end"]) - minute(phase["start"]) < 45
            or any(phase.get(k) for k in ("autonomous", "adjustment", "journey"))
            or not re.search(r"画(?:一|了|道)|划(?:一|了)|点(?:一|了)|翻(?:开|了|一)|拧开|擦了|抿了|拿起|夹起|写下|按了|拨了|系好|拉开", event)):
        return event
    for pattern, activity in (("练琴|吉他|谱纸|琴谱|小节|拨片", "练琴，间或停下来休息"),
                              ("书页|翻书|小说|书签", "看书或歇一会儿"),
                              ("花盆|盆栽|园艺|浇水", "照看植物")):
        if re.search(pattern, event):
            return activity
    return phase.get("label") or "自由活动"
