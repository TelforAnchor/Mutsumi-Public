"""角色的本地墙钟、相对时长与发送前的明确报时校对。"""

import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from app.core.rest import window


def local(now, settings):
    name = getattr(settings, "timezone", None)
    if not isinstance(name, str) or not name:
        return now
    zone = ZoneInfo(name)
    return now.astimezone(zone) if now.tzinfo else now.replace(tzinfo=zone)


def minutes(left, right):
    return int(
        (
            right.replace(second=0, microsecond=0).timestamp()
            - left.replace(second=0, microsecond=0).timestamp()
        )
        // 60
    )


def facts(clock, now, *, role=None, since=None):
    """Never consult a second system clock, including in previews and replay."""
    current = (
        now.astimezone(clock.tz) if isinstance(getattr(clock, "tz", None), ZoneInfo) and now.tzinfo else now
    )
    zone = str(current.tzinfo or "本地时间")
    data = {"zone": zone, "at": current.isoformat(timespec="seconds")}
    if (
        current.tzinfo
        and isinstance(getattr(clock, "tz", None), ZoneInfo)
        and all(hasattr(clock, k) for k in ("live_sleep_start", "live_sleep_end"))
    ):
        pair = window(clock, current)
        if pair:
            bed, wake = pair
            if current >= wake:
                bed += timedelta(days=1)
            data["bedtime"] = bed.strftime("%H:%M")
            data["toBed"] = minutes(current, bed)
    if since is not None and 0 <= since <= current.timestamp():
        data["watchMinutes"] = int((current.timestamp() - since) // 60)
    if role is not None:
        pace = getattr(role, "pace", {}) or {}
        if "elapsed" in pace:
            data["phaseMinutes"] = pace["elapsed"]
        scene = getattr(role, "scene", {}) or {}
        duty = (scene.get("shared") or {}).get("duty") or {}
        if duty.get("at"):
            due = datetime.fromisoformat(duty["at"])
            data["duty"] = duty["event"]
            data["toDuty"] = max(0, minutes(current, due))
        position = scene.get("user_position") or {}
        if position.get("at") and (
            scene.get("proximity") == "暂时离开视野" or scene.get("scene_source") == "user_departure"
        ):
            try:
                left = datetime.fromisoformat(position["at"])
                if left.tzinfo and left <= current:
                    data["awayMinutes"] = minutes(left, current)
            except (TypeError, ValueError):
                pass
    return data


def guidance(clock, now, *, role=None, since=None):
    info = facts(clock, now, role=role, since=since)
    zone = "北京时间" if info["zone"] == "Asia/Shanghai" else info["zone"]
    at = info["at"]
    parts = [f"【此刻】{zone} {at[:10]} {at[11:]}"]
    if "toBed" in info:
        left = info["toBed"]
        parts.append(
            f"距通常就寝 {info['bedtime']} 还有{left}分钟"
            if left > 0
            else f"通常就寝 {info['bedtime']} 已到或已过{-left}分钟"
        )
    if "toDuty" in info:
        parts.append(f"距{info['duty']}开始约{info['toDuty']}分钟")
    for field, label in (
        ("phaseMinutes", "当前时段已过"),
        ("watchMinutes", "这次连续陪伴约"),
        ("awayMinutes", "他离开视野约"),
    ):
        if field in info:
            parts.append(f"{label}{info[field]}分钟")
    return (
        "，".join(parts)
        + "。报时按此时钟，不换算角色所在地。画面、旧消息和约定中的时间各有出处。无需主动报时。"
    )


# Match standalone present-time assertions, never search-and-replace numbers in free text.
_NUMBER = r"(?:[0-9]{1,2}|[零〇一二两三四五六七八九十]{1,3})"
_CLAIM = re.compile(
    r"(?P<intro>现在(?:是|才|都|已经)?|都已经|已经|都|才|这会儿(?:才|都|已经)?|看了眼时间，)?"
    r"(?P<near>快到|快|马上到|马上就到|差不多到)?"
    r"(?P<period>凌晨|早上|上午|中午|下午|晚上|夜里|深夜)?"
    r"(?P<h>"
    + _NUMBER
    + r")(?:(?:点|时)(?P<minute>半|一刻|三刻|整|"
    + _NUMBER
    + r"分?)?|[:：](?P<digital>[0-5]\d))"
    r"(?P<end>了|啦|了啊|了呢)?"
)
_CONTEXT = re.compile(
    r"昨天|昨晚|明天|明早|今晚要|前天|后天|那天|当时|那时|那会儿|那晚|上周|以前|那次|早些时候|记得|刚才|之前|以后|约好|约定|到时候|等到|如果|要是|假如|他说|她说|你说|说的是|台词|引用|画面|片[子中]|视频|电影|字幕|剧情|剧里|游戏里|动画里|钟上|那边|日本|东京|时差|时间戳|[“”「」『』\"‘’《》]|https?://"
)
_DIGITS = "零一二三四五六七八九"


def number(text):
    if text.isdigit():
        return int(text)
    text = text.replace("两", "二").replace("〇", "零")
    if "十" in text:
        a, b = text.split("十", 1)
        if len(a) > 1 or len(b) > 1 or "十" in b:
            return 99
        return (_DIGITS.index(a) if a else 1) * 10 + (_DIGITS.index(b) if b else 0)
    return int("".join(str(_DIGITS.index(c)) for c in text))


def spoken(n):
    if n < 10:
        return _DIGITS[n]
    return (_DIGITS[n // 10] if n >= 20 else "") + "十" + (_DIGITS[n % 10] if n % 10 else "")


def _correct(clause, now, direct=False):
    match = _CLAIM.fullmatch(clause)
    if not match or not (direct or match["end"] or (match["intro"] or "").startswith("现在")):
        return clause
    h = number(match["h"])
    minute = match["minute"] or match["digital"] or ""
    m = {"": 0, "整": 0, "半": 30, "一刻": 15, "三刻": 45}.get(minute)
    if m is None:
        m = number(minute.removesuffix("分"))
    if h > 24 or m > 59 or (h == 24 and m):
        return clause
    period = match["period"]
    if period in ("下午", "晚上", "中午", "夜里", "深夜") and 0 < h < 12:
        h += 12
    if h == 12 and period in ("凌晨", "晚上", "深夜", "夜里"):
        h = 0
    # Spoken hours are normally on a 12-hour dial. Digital times use a 24-hour dial.
    cycle = 720 if not period and not match["digital"] and 1 <= h <= 12 else 1440
    delta = (60 * (h - now.hour) + m - now.minute) % cycle
    if match["near"]:
        if 0 < delta <= 15:
            return clause
    elif (-delta) % cycle <= (1 if minute else 5):
        return clause
    if match["digital"] is not None:
        replacement = now.strftime("%H:%M")
    else:
        hour = now.hour % 12 or 12
        replacement = spoken(hour) + "点"
        if now.minute:
            replacement += ("零" if now.minute < 10 else "") + spoken(now.minute) + "分"
    return ("现在" if match["intro"] else "") + replacement + ("了" if match["end"] else "")


def correct(text, now, *, direct=False):
    if not isinstance(text, str) or not text or not re.search(r"点|时|[:：]\d", text):
        return text
    # Scope to sentences; quote marks and reported times opt out conservatively.
    if re.search(r'[“”「」『』"‘’《》]', text):
        return text
    sentences = re.split(r"([。！？!?\n]+)", text)
    for i in range(0, len(sentences), 2):
        sentence = sentences[i]
        if _CONTEXT.search(sentence) or (i + 1 < len(sentences) and re.search("[?？]", sentences[i + 1])):
            continue
        chunks = re.split(r"([，,。…\s]+)", sentence)
        for j in range(0, len(chunks), 2):
            value = chunks[j]
            if not value:
                continue
            if (
                j
                and any(chunks[:j])
                and not re.fullmatch(
                    r"(?:嗯|唔|啊|诶|看了眼时间|现在|[（(][^）)]*[）)])?[，,。…\s]*", "".join(chunks[:j])
                )
            ):
                continue
            chunks[j] = _correct(value, now, direct=direct and len([c for c in chunks[::2] if c]) == 1)
        sentences[i] = "".join(chunks)
    return "".join(sentences)


# Only a single, affirmative reference to an imminent booked activity is eligible.
_SLOT = re.compile(
    rf"(?:^|[，,。…\n）])(?:还有|赶不上|会错过|我们|晚上|今晚)?"
    rf"(?P<stamp>(?P<h>{_NUMBER})点(?:(?P<m>{_NUMBER})分?)?)"
    r"(?:的|有|要看|要去|要一起看)(?P<name>[\u4e00-\u9fff]{2,10})(?=[，,。…\n！!]|$)"
)
_UNCERTAIN = re.compile(r"改到|改成|改约|改天再约|推迟|提前|不如|要不|好像|也许|大概|大约|可能|听说|转述|取消|本来|原来|改期|我说|我记得|后天")


def guard_booking(reply, now, bookings, user_text):
    """Keep the clock on a named activity, never infer which appointment a bare hour means."""
    text = "\n".join(reply.bubbles) or reply.text
    if not text or _CONTEXT.search(text) or _UNCERTAIN.search(text) or _CLAIM.search(user_text):
        return
    matches = list(_SLOT.finditer(text))
    if len(matches) != 1 or len(_CLAIM.findall(text)) != 1:
        return
    match = matches[0]
    if re.match(r"[^。！!\n]*[?？]", text[match.end():]):
        return
    name = match["name"].removesuffix("了")
    slots = [s for s in bookings if len(name) >= 2 and name in s["activity"]]
    if len(slots) != 1:
        return
    start = datetime.fromisoformat(slots[0]["start"]).replace(tzinfo=now.tzinfo)
    if start.date() != now.date() or not 0 < minutes(now, start) <= 60:
        return
    hour = number(match["h"])
    minute = number(match["m"] or "零")
    same_hour = hour == start.hour or (1 <= hour <= 12 and hour % 12 == start.hour % 12)
    # A leading digit occasionally drops out of a Chinese hour while minutes stay exact.
    lost_digit = spoken(start.hour)[1:] == match["h"] and start.hour >= 13 and not same_hour
    if not ((same_hour and not match["m"] and start.minute)
            or (lost_digit and minute == start.minute and minute)):
        return
    stamp = match["stamp"]
    correct_stamp = spoken(start.hour) + "点" + ("零" if start.minute < 10 else "") + spoken(start.minute) + "分"
    reply.text = reply.text.replace(stamp, correct_stamp, 1)
    reply.bubbles = [s.replace(stamp, correct_stamp, 1) for s in reply.bubbles]
    reply.text_ja = ""
    reply.memory_note = ""
    reply.warnings.append("appointment_time_corrected")


def guard(reply, now, settings, *, user_text=""):
    if (
        not getattr(settings, "clock_report_guard", True)
        or not isinstance(now, datetime)
        or not hasattr(reply, "bubbles")
    ):
        return
    at = now if now.tzinfo else local(now, settings)
    original = "\n".join(reply.bubbles) or reply.text
    question = user_text.strip() if isinstance(user_text, str) else ""
    if _CONTEXT.search(question) and re.search(r"几点|什么时候|时间|报时|台词|复述|重复|照着说", question):
        return
    direct = bool(
        re.fullmatch(
            r"(?:睦[，, ]*)?(?:现在|这会儿)?(?:是|都|已经)?几点(?:钟)?(?:了|啦|啊|呢)?[？?。！!]*", question
        )
    )
    if _CONTEXT.search(original):
        return
    text = correct(reply.text, at, direct=direct)
    bubbles = [correct(b, at, direct=direct) for b in reply.bubbles]
    if text != reply.text or bubbles != reply.bubbles:
        reply.text, reply.bubbles = text, bubbles
        reply.warnings.append("clock_report_corrected")
        # A second language script or proposed memory may still contain the old time.
        reply.text_ja = ""
        reply.memory_note = ""
