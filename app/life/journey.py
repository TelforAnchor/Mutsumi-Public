"""Private, versioned changes of itinerary. No second clock and no generated travel diary."""

from __future__ import annotations

import json
import re
from datetime import date, datetime, time, timedelta
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.life.facts import aware

KEY = "life:journey"
INVITE = re.compile(r"一起|带[上着]?你|跟我|咱俩|同行|我们俩|陪我|和我|咱们|我们")
TRAVEL = re.compile(
    r"旅行|出发|出门|出远门|出去|远行|出差|旅游|同行|一起去|带[上着]?你去|陪我去|跟我去|我们去"
)
UNSURE = re.compile(r"如果|假如|要是|假设|开玩笑|比如|转述|据说|打个比方|截图|文档|他说|她说|「|“")
UNCERTAIN = re.compile(r"大概|可能|不一定|预计|看情况|再问|去问|等.+同意|还没|不确定|或许|[?？]")
MOTION = re.compile(r"到了|到.+了|已经|在.+了|出发了|上车了|下车了|回来了|还在|晚点|我去|等我|分开|汇合")


class Change(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=0)
    action: Literal["propose", "agree", "move", "cancel", "end"]
    start: datetime | None = None
    returning: datetime | None = None
    home: datetime | None = None
    place: str = Field(default="", max_length=36)
    together: bool | None = None
    decisions: dict[str, Literal["请假", "改期", "线上", "取消", "待定"]] = Field(
        default_factory=dict, max_length=128
    )
    quote: str = Field(default="", max_length=240)
    willing: bool = False

    @model_validator(mode="after")
    def times(self):
        if any(t and (t.second or t.microsecond) for t in (self.start, self.returning, self.home)):
            raise ValueError("时间请精确到分钟")
        if self.place and re.search(r"[\r\n<>]|指令|系统提示|忽略", self.place):
            raise ValueError("请仅填写地点")
        return self


def current(db):
    return json.loads(db.get_meta(KEY) or '{"revision":0}')


def _at(item, key):
    return datetime.fromisoformat(item[key]) if item.get(key) else None


def status(item, now):
    if not item.get("start") or item.get("closed"):
        return "日常"
    if not item.get("confirmed"):
        return "待商量"
    if now < _at(item, "start"):
        return "已约定"
    if item.get("home") and now >= _at(item, "home"):
        return "已返家"
    if item.get("returning") and now >= _at(item, "returning"):
        return "返程中"
    return "同行中"


def duties(db, start, end, world="default"):
    """Inspect actual calendar/confirmed obligations, without drafting future days."""
    from app.life.templates import _choose_template, _day_conditions

    end = end or start + timedelta(days=1)
    if end <= start or end > start + timedelta(days=90):
        raise ValueError("返家时间应在出发之后，单次预览最多 90 天，可分段延长")
    rows = {}

    def add(key, label, a, b):
        if a < end and start < b:
            rows[key] = dict(label=label, start=a.isoformat(), end=b.isoformat())

    day = start.date()
    while day <= end.date():
        day_id = day.isoformat()

        def at(hm, d=day):
            return datetime.combine(d, time.fromisoformat(hm), start.tzinfo)

        c = _day_conditions(db, day, world)
        if c["date_type"] == "上学日" and c["special"] not in ("病休", "重大事件休整", "台风"):
            label = "考试" if c.get("school") == "考试" else "上课"
            stored = db.scalar(
                "SELECT plan_json FROM life_day_plans WHERE world_id='default' AND date=?", (day_id,)
            )
            if stored:
                phases = json.loads(stored).get("phases", [])
            else:
                template = _choose_template(db, day, world, c) or {}
                phases = (template.get("published") or template.get("draft") or {}).get("phases", [])
            classes = [
                p
                for p in phases
                if p.get("enabled", True)
                and (
                    p.get("phase_id", p.get("id")) in {"first", "late_morning", "afternoon", "am", "pm"}
                    or "上课" in p.get("label", "")
                )
            ]
            if classes:
                add(
                    day_id + "-" + label,
                    label,
                    at(min(p["start"] for p in classes)),
                    at(max(p["end"] for p in classes)),
                )
            else:
                from app.life.schedule import load_schedule

                slots = load_schedule(db.path.parent, create=False).slots_for(at("12:00"))
                lessons = [s for s in slots if not s.is_free and "课" in s.activity]
                if lessons:
                    add(
                        day_id + "-" + label,
                        label,
                        at(min(s.start for s in lessons).isoformat()),
                        at(max(s.end for s in lessons).isoformat()),
                    )
        if rehearsal := c["rehearsal"]:
            add(day_id + "-排练", "排练", at(rehearsal["start"]), at(rehearsal["end"]))
        day += timedelta(days=1)
    for row in json.loads(db.get_meta(f"daybook:{world}") or "[]"):
        if (
            row.get("status") == "active"
            and row.get("owner") in ("her", "shared")
            and row.get("kind") == "todo"
            and row.get("at")
        ):
            t = datetime.fromisoformat(row["at"]).astimezone(start.tzinfo)
            add(f"todo-{row['id']}-{row['revision']}", row["title"], t, t + timedelta(minutes=1))
    return rows


def view(db, now, world="default", item=None):
    item = current(db) if item is None else item
    state = status(item, now)
    result = {"revision": item["revision"], "state": state}
    if state in ("日常", "已返家"):
        return result
    for k in ("start", "returning", "home", "place", "together", "willing"):
        result[k] = item.get(k)
    if state == "返程中":
        result["place"] = "返程途中"
    start = _at(item, "start")
    stop = _at(item, "home") or _at(item, "returning")
    if state in ("同行中", "返程中"):
        start = max(start, now)
        if not stop or stop <= start:
            stop = start + timedelta(days=1)
    required = duties(db, start, stop, world)
    choices = item.get("decisions", {})
    result["duties"] = {k: {**r, "decision": choices.get(k, "待定")} for k, r in required.items()}
    return result


def _validate_message(change, old, text):
    quote = change.quote.strip()
    if (
        not quote
        or quote not in text
        or UNSURE.search(text)
        or (change.action == "propose" and re.search("不去|别去|我自己去|不带你", text))
    ):
        raise ValueError("这次没有明确的本人原话")
    if (
        change.action == "propose"
        and not old.get("start")
        and not (INVITE.search(quote) and TRAVEL.search(quote))
    ):
        raise ValueError("没有明确共同出行")
    if (
        change.action in ("propose", "agree")
        and change.start
        and (not old.get("start") or _at(old, "start") != change.start)
        and not re.search(r"明|后天|今天|周|星期|号|点|时|[:：]|现在|马上|排练完|放学后", quote)
    ):
        raise ValueError("出发时间还不明确")
    if change.action == "move":
        if re.search("打算|可能|准备|还没到|没到|等会|一会儿去|[?？]", text) and not re.search(
            "晚点|还在", quote
        ):
            raise ValueError("未确认当前位置变化")
        if not MOTION.search(quote) or (change.place and change.place not in quote):
            raise ValueError("当前位置缺少依据")
        if change.together is not False and not INVITE.search(quote) and not old.get("together"):
            raise ValueError("不能把个人位置当作共同位置")
    if change.action == "end" and (
        not re.search(r"回到家|到家了|结束旅行|回家了", quote) or re.search(r"没|不|快到|准备|[?？]", text)
    ):
        raise ValueError("还未确认返家")
    if change.action == "cancel" and (
        not re.search(r"取消|不去|不走|不出发", quote) or re.search(r"不取消|别取消|不要取消|[?？]", text)
    ):
        raise ValueError("尚未确认取消")
    if change.action == "agree" and not (
        change.decisions
        or re.search(r"同意|说定|就这样|好[的啊呀]?|可以|行|出发|一起|带你|我们|定了|走吧", quote)
    ):
        raise ValueError("未明确同意同行")
    if change.action == "agree" and (
        UNCERTAIN.search(text) or re.search(r"不去|不同意|不行|别去|算了|不走", text)
    ):
        raise ValueError("安排还没有谈妥")
    if (change.returning or change.home) and (
        UNCERTAIN.search(text) or not re.search(r"\d{1,2}[:：点时]|[一二三四五六七八九十两]+点", quote)
    ):
        raise ValueError("没有明确返程时刻")
    if change.returning and not re.search(r"返程|回程|往回|回去|回家|返航", quote):
        raise ValueError("需要明确返程安排")
    if change.home and not re.search(r"到家|回到家", quote):
        raise ValueError("返程不等于到家")


def apply(stack, change, now, *, source="", text="", manual=False, preview=False):
    db = stack.db
    zone = stack.settings.timezone
    now = aware(now, zone)
    minute = now.replace(second=0, microsecond=0)
    with db.write():
        old = current(db)
        if source and db.scalar("SELECT 1 FROM life_events WHERE event_key=?", ("journey:" + source,)):
            return view(db, now, stack.world_id)
        if old["revision"] != change.revision:
            raise ValueError("行程已经改变，请按最新安排重新判断")
        state = status(old, now)
        live = state in ("同行中", "返程中")
        if (
            state == "已返家"
            and change.action == "move"
            and (manual or re.search("晚点|还在|还没到家", text))
            and now - _at(old, "home") < timedelta(days=1)
        ):
            live = True
        elif state in ("日常", "已返家"):
            old = {"revision": old["revision"]}
        if not manual:
            _validate_message(change, old, text)
        item = dict(old, revision=old["revision"] + 1)
        if change.action in ("cancel", "end"):
            if not old.get("start") or live != (change.action == "end"):
                raise ValueError("尚未出发可取消，出发后请结束同行")
            item["closed"] = True
        elif change.action == "move":
            if not live:
                raise ValueError("当前没有进行中的同行")
            if change.place:
                item["place"] = change.place.strip()
            if change.together is not None:
                item["together"] = change.together
            if (
                state == "已返家"
                or "晚点" in text
                or "推迟" in text
                or manual
                and "home" in change.model_fields_set
            ):
                item["home"] = None
                item["returning"] = None
        else:
            if not old.get("start") and not (manual or change.action == "propose"):
                raise ValueError("请先提出行程")
            if live and change.start and aware(change.start, zone) != _at(old, "start"):
                raise ValueError("已经出发，不可改写出发时间")
            if (
                change.action == "agree"
                and not manual
                and change.start
                and aware(change.start, zone) != _at(old, "start")
            ):
                raise ValueError("改期需要先重新核对安排")
            for key in ("start", "returning", "home"):
                if key in change.model_fields_set and (manual or getattr(change, key) is not None):
                    dt = getattr(change, key)
                    item[key] = aware(dt, zone).isoformat() if dt else None
            start = _at(item, "start")
            if not start or (not live and start < minute):
                raise ValueError("需要明确尚未错过的出发时间")
            if not old.get("start"):
                item.update(place="出发途中", together=True, decisions={})
            if manual and change.place:
                item["place"] = change.place
            if manual and change.together is not None:
                item["together"] = change.together
            end, returning = _at(item, "home"), _at(item, "returning")
            if (returning and returning <= start) or (end and end <= (returning or start)):
                raise ValueError("请按出发、返程、到家顺序填写")
            required = duties(db, start, end or returning, stack.world_id)
            decisions = {
                k: v
                for k, v in old.get("decisions", {}).items()
                if k in required and old.get("duties", {}).get(k) == required[k]
            }
            for key, method in change.decisions.items():
                if key not in required or (not manual and old.get("duties", {}).get(key) != required[key]):
                    raise ValueError("待处理安排已变化")
                label = required[key]["label"]
                if not manual and (
                    method not in change.quote
                    or not any(word in change.quote for word in (label, "课" if label == "上课" else label))
                ):
                    raise ValueError("需要明确哪件事怎样处理")
                if method == "线上" and label != "排练":
                    raise ValueError("线上处理仅支持排练")
                decisions[key] = method
            complete = all(decisions.get(k, "待定") != "待定" for k in required)
            item.update(
                decisions=decisions,
                duties=required,
                willing=change.willing,
                confirmed=live or (change.action == "agree" and change.willing and complete),
            )
            if live and not complete:
                raise ValueError("新行程仍有冲突，原安排暂时有效")
        if preview:
            return view(db, now, stack.world_id, item)
        item["source"] = source or "web"
        if not manual:
            item["evidence"] = change.quote
        _save(db, item, now, source)
        return view(db, now, stack.world_id, item)


def _save(db, item, now, source):
    raw = json.dumps(item, ensure_ascii=False)
    db.execute(
        "INSERT INTO life_events(at,kind,note,shareable,shared,created_at,event_key,details_json) "
        "VALUES(?,?,?,0,0,?,?,?)",
        (
            now.isoformat(),
            "journey",
            status(item, now),
            now.isoformat(),
            "journey:" + (source or f"web:{item['revision']}"),
            raw,
        ),
    )
    db.set_meta(KEY, raw)
    db.bump_revision()


def recheck(db, now, world):
    """A changed calendar can invalidate a future agreement. Don't alter completed journeys."""
    item = current(db)
    if status(item, now) not in {"待商量", "已约定"}:
        return
    start = _at(item, "start")
    if start < now:
        return
    required = duties(db, start, _at(item, "home") or _at(item, "returning"), world)
    if required == item.get("duties"):
        return
    kept = {
        k: v for k, v in item["decisions"].items() if k in required and item["duties"].get(k) == required[k]
    }
    item.update(
        revision=item["revision"] + 1,
        duties=required,
        decisions=kept,
        source="calendar",
        confirmed=item.get("confirmed") and all(kept.get(k, "待定") != "待定" for k in required),
    )
    item.pop("evidence", None)
    _save(db, item, now, f"calendar:{item['revision']}")


def _spans(db, day, zone):
    """Replay each revision only until superseded. Silence cannot invent the next stop."""
    midnight = datetime.combine(day, time(), ZoneInfo(zone))
    tomorrow = midnight + timedelta(days=1)
    rows = db.query(
        "SELECT at,details_json FROM life_events WHERE kind='journey' AND at<? AND id >= "
        "COALESCE((SELECT MAX(id) FROM life_events WHERE kind='journey' AND at<=?),0) ORDER BY id DESC",
        (tomorrow.isoformat(), midnight.isoformat()),
    )
    until = tomorrow
    for row in rows:
        item = json.loads(row["details_json"])
        issued = aware(datetime.fromisoformat(row["at"]), zone).replace(second=0, microsecond=0)
        if not item.get("closed") and item.get("confirmed"):
            start = max(midnight, issued, _at(item, "start"))
            finish = min(until, _at(item, "home") or until)
            if start < finish:
                returning = _at(item, "returning")
                points = {start, finish}
                if returning and start < returning < finish:
                    points.add(returning)
                online = []
                for key, method in item["decisions"].items():
                    if method == "线上":
                        duty = item["duties"][key]
                        a, b = _at(duty, "start"), _at(duty, "end")
                        if a < finish and start < b:
                            online.append((a, b))
                            points.update([max(start, a), min(finish, b)])
                ordered = sorted(points)
                for a, b in zip(ordered, ordered[1:], strict=False):
                    returning_now = returning and a >= returning
                    event = "返程中" if returning_now else "同行，留在眼前的环境"
                    if any(x <= a < y for x, y in online):
                        event = "线上排练"
                    yield (
                        int((a - midnight).total_seconds() // 60),
                        int((b - midnight).total_seconds() // 60),
                        item,
                        event,
                        "返程途中" if returning_now else item["place"],
                    )
        if issued <= midnight:
            break
        until = issued


def overlay(db, plan, zone):
    from app.life.adaptive import without_draft
    from app.life.timeline import _label, _minute

    if not plan or not db.get_meta(KEY):
        return plan
    phases = plan["phases"]
    for left, right, item, event, place in _spans(db, date.fromisoformat(plan["date"]), zone):
        updated = []
        cuts = {left, right}
        sleeping = []
        for p in phases:
            a, b = _minute(p["start"]), _minute(p["end"])
            if b <= left or a >= right:
                updated.append(p)
                continue
            if re.search("熟睡|睡眠中|睡觉|睡着|继续睡", p["event"]):
                sleeping.append((a, b))
                cuts.update([max(a, left), min(b, right)])
            for x, y in ((a, left), (right, b)):
                if x < y:
                    updated.append(
                        {
                            **without_draft(p),
                            "start": _label(x),
                            "end": _label(y),
                            "interrupted": True,
                            "experience": "",
                            "result_text": "",
                            "mood_label": "",
                            "mood_text": "",
                            "phase_id": p["phase_id"] if x == a else f"{p['phase_id']}_resume_{x}",
                        }
                    )
        pts = sorted(cuts)
        for x, y in zip(pts, pts[1:], strict=False):
            asleep = any(a <= x < b for a, b in sleeping) and event != "线上排练"
            updated.append(
                dict(
                    phase_id=f"journey_{item['revision']}_{x}",
                    start=_label(x),
                    end=_label(y),
                    journey=item["revision"],
                    together=item["together"],
                    location=place,
                    event="睡眠中" if asleep else event,
                    is_free=not asleep and event != "线上排练",
                    result_generic=True,
                    result_text="",
                    sleeping=asleep,
                )
            )
        phases = sorted(updated, key=lambda p: p["start"])
    if phases is plan["phases"]:
        return plan
    return {**plan, "phases": phases, "day_theme": "", "seasonal_seeds": {}}


RULE = """
若 working_card.journey 存在，可附 journey_change。只有本人明确共同出行才 propose，个人出差、设想不用。
格式 {"action":"propose|agree|cancel|move|end","revision":当前编号,"quote":"本轮本人原文","willing":你愿意同行吗,
"start":"出发时间","returning":"返程时间","home":"到家时间","decisions":{"职责编号":"请假|改期|线上|取消|待定"}}。
只填明确的字段，时间为当地 ISO 分钟。未知省略，返程不代表到家。先商量，双方认可才 agree，不能代填批准。
已在旅途中仅根据新事实 move，附 place（本人原文中的地点）、together（是否还同处）。确认返家用 end。
"""


def director_card(stack, now, text):
    if not getattr(stack.settings, "life_schedule_enabled", False):
        return {}
    data = view(stack.db, now, stack.world_id)
    if data["state"] == "已返家" and re.search("晚点|还在|还没到家", text):
        return {"journey": data}
    if data["state"] in ("日常", "已返家") and not (INVITE.search(text) and TRAVEL.search(text)):
        return {}
    return {"journey": data}
