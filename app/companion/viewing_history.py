"""Read-only replay. Never infer a missed evening from a missing device receipt."""
import json
import re
from datetime import datetime, timedelta
from statistics import median


def replay(stack, conversation, now):
    """A single local evening contributes at most one vote, across devices."""
    start = (now - timedelta(days=28)).replace(hour=0, minute=0, second=0, microsecond=0)
    today = now.date().isoformat()
    days = {}
    for row in stack.db.query(
            "SELECT date,plan_json FROM life_day_plans WHERE world_id='default' AND date BETWEEN ? AND ? "
            "AND json_valid(plan_json)", (start.date().isoformat(), today)):
        plan = json.loads(row["plan_json"])
        if not isinstance(plan, dict) or not isinstance(plan.get("conditions"), dict):
            continue
        kind = plan["conditions"].get("date_type")
        if kind:
            days[row["date"]] = kind
    watches = {}
    excuses = {}
    skipped = {}
    reason = re.compile("改天|明天|下次|出差|旅行|加班|忙|累|有事|休息|生病|断网|改约|临时开会")
    for row in stack.db.query(
            "SELECT day,time_of_day,event_elements FROM episodes WHERE world_id=? "
            "AND day BETWEEN ? AND ? AND archived=0 AND source='companion_watch' "
            "AND title LIKE '一起看视频%' AND json_valid(event_elements)",
            (stack.world_id, start.date().isoformat(), today)):
        info = json.loads(row["event_elements"])
        if (not isinstance(info, dict) or info.get("conversation_id") != conversation
                or type(info.get("observations")) is not int or info["observations"] < 2):
            continue
        try:
            stamp = datetime.fromisoformat(row["day"] + "T" + row["time_of_day"]).replace(tzinfo=now.tzinfo)
        except ValueError:
            continue
        if stamp.hour >= 18 and stamp <= now:
            watches.setdefault(row["day"], []).append(stamp.hour * 60 + stamp.minute)

    for row in stack.db.query(
            "SELECT role,epoch,content,meta_json FROM messages WHERE world_id=? AND conversation_id=? "
            "AND epoch BETWEEN ? AND ? AND json_valid(meta_json) AND ("
            "(role='assistant' AND json_extract(meta_json,'$.source')='companion_watch') OR "
            "(role='user' AND length(content)<=100)) ORDER BY epoch,id",
            (stack.world_id, conversation, start.timestamp(), now.timestamp())):
        dt = datetime.fromtimestamp(row["epoch"], now.tzinfo)
        day = dt.date().isoformat()
        if row["role"] == "assistant":
            meta = json.loads(row["meta_json"])
            if (meta.get("activity") == "video" and dt.hour >= 18 and meta.get("observed_at")
                    and meta.get("delivery_status") == "confirmed" and not meta.get("partial")):
                try:
                    observed = datetime.fromisoformat(meta["observed_at"])
                    if observed.tzinfo is None or not 0 <= (dt - observed).total_seconds() <= 600:
                        continue
                except (TypeError, ValueError):
                    continue
                watches.setdefault(day, []).append(dt.hour * 60 + dt.minute)
            continue
        # Count only explicit changes, never anyone's silence or an unconfirmed plan.
        line = row["content"]
        if re.search(r"如果|听说|假如|比如|[？?「」“”]|不是|昨天|他说|她说|可能|也许|要是", line):
            continue
        # A reason or change of plan often arrives in the next message.
        follow_up = day in skipped and 0 <= row["epoch"] - skipped[day] <= 1800
        tonight = re.search("今晚|今天晚上|今夜", line)
        if not tonight and not follow_up:
            continue
        if re.search(r"还是一起看|继续一起看|改成一起看", line) and not re.search("明天|下次|改天", line):
            skipped.pop(day, None)
            excuses.pop(day, None)
            continue
        if follow_up and reason.search(line):
            excuses[day] = "已有安排或说明"
            continue
        if not tonight or not re.search("不看(?:视频|电影|剧|动画|番)|不一起看|(?:视频|电影|剧|动画|番).{0,6}不看", line):
            continue
        skipped[day] = row["epoch"]
        if reason.search(line):
            excuses[day] = "已有安排或说明"

    kind = days.get(today)
    observed, weights, nights = [], [], []
    for age in range(28, 0, -1):
        date = (now.date() - timedelta(days=age)).isoformat()
        if not kind or days.get(date) != kind:
            continue
        if date in watches:
            observed.append(min(watches[date]))
            value = 1
        elif date in skipped and date not in excuses:
            value = 0
        else:
            continue
        weights.append(0.5 ** (age / 14))
        nights.append(value)
    proportion = sum(w*n for w,n in zip(weights,nights)) / sum(weights) if weights else None
    typical = int(median(observed)) if len(observed) >= 3 and proportion >= .6 else None
    status = ("今晚已有一起观看的记录" if today in watches else excuses.get(today) or
              ("今晚明确说不一起看" if today in skipped else "今晚情况未知，不推测缺席"))
    return dict(dayType=kind or "未取得当天校历", seen=len(observed), comparable=len(nights),
                time=f"{typical//60:02d}:{typical%60:02d}" if typical else "",
                status=status, difference=bool(typical and today in skipped and today not in watches
                                             and today not in excuses and now.hour*60+now.minute >= typical+30))

