"""One personal desk, with explicit user authority for all timed side effects."""
from datetime import datetime, timedelta
import hashlib
import json
import re
import uuid
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.life.plans import add_reminder, denied_reminder, explicit_wakeup

DEVICE = {"alarm", "wake", "timer"}
VOICE = {"reminder", "wake"}
ALARM = r"闹钟|闹铃|定闹|设闹"
WAKE = r"(?:喊|叫|唤醒|叫醒|喊醒)我.{0,6}起床|(?:叫醒|喊醒|唤醒)我"
DENY = r"(?:别|不要|不用|不必|无需|不想|不需要|不许|取消|假如|假设|比如|举例).{0,18}(?:闹|叫|提醒|倒计时|计时|唤醒|喊)"
ASK = r"提醒|叫我|喊我|叫醒我|喊醒我|唤醒我"
REPEAT = r"每天|每日|工作日|周一到周五|每周|每星期|每个星期|每晚|每早|天天|每逢"


class Entry(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    action: Literal["add", "edit", "done", "cancel", "list", "draft", "activate"]
    kind: Literal["todo", "reminder", "alarm", "timer", "wake", "thought"] = "todo"
    owner: Literal["me", "her", "shared", "help"] = "me"
    id: str = ""
    title: str = Field("", max_length=160)
    quote: str = Field("", max_length=500)
    at: str = ""
    repeat: Literal["once", "daily", "weekdays", "weekly"] = "once"
    revision: int = 0
    punctual: bool = False


def _key(stack):
    return f"daybook:{stack.world_id}"


def entries(stack):
    return json.loads(stack.db.get_meta(_key(stack)) or "[]")


def save(stack, rows):
    stack.db.set_meta(_key(stack), json.dumps(rows, ensure_ascii=False, separators=(",", ":")))


def photos(stack):
    return json.loads(stack.db.get_meta(f"album:{stack.world_id}") or "[]")


def keep_photo(stack, ref, idea, picture, now):
    with stack.db.write():
        rows = photos(stack)
        rows.insert(0, dict(id=ref, idea=idea, picture=picture, at=now.isoformat()))
        stack.db.set_meta(f"album:{stack.world_id}", json.dumps(rows, ensure_ascii=False))


def brief(stack, now, limit=12, *, topic=""):
    """Project current work first. Keep drafts searchable but never executable."""
    from app.memory.habit_selection import grams

    query = grams(topic)
    def priority(t):
        at = datetime.fromisoformat(t["at"]) if t["at"] else None
        delta = (at - now).total_seconds() if at else None
        relevant = len(query & grams(t["title"]))
        near = delta is not None and -86400 <= delta <= 86400
        stale = delta is not None and delta < -86400
        return (t["status"] == "draft", not near, -relevant, stale,
                abs(delta) if delta is not None else float("inf"),
                -datetime.fromisoformat(t["updated"]).timestamp() if t.get("updated") else 0)
    rows = [t for t in entries(stack) if t["status"] in ("active", "draft")]
    rows.sort(key=priority)
    return [{k: t[k] for k in ("id","title","kind","owner","at","repeat","status","device","revision")}
            for t in rows[:limit]]


def trigger(stack, now):
    return [[t["id"], t["revision"]] for t in entries(stack)
            if t["status"] == "active" and t["kind"] in {"thought", "todo"}
            and (not t["at"] or datetime.fromisoformat(t["at"]) <= now)]


def close_thought(stack, uid, now, status):
    with stack.db.write():
        rows = entries(stack)
        for t in rows:
            if t["id"] == uid and t["kind"] == "thought" and t["status"] == "active":
                t.update(status=status, updated=now.isoformat())
                save(stack, rows)
                return True
    return False


def _advance(at, repeat, now):
    if repeat == "once":
        return None
    while at <= now or (repeat == "weekdays" and at.weekday() > 4):
        at += timedelta(days=7 if repeat == "weekly" else 1)
    return at


def _schedule(stack, t, conversation, now):
    if t["kind"] in VOICE and t["status"] == "active":
        t["reminder"] = add_reminder(stack.db, stack.world_id, conversation, datetime.fromisoformat(t["at"]),
                                     t["title"], now=now, wake=t["punctual"])


def reconcile(stack, conversation, now):
    """Advance only after the reminder worker has settled delivery. Never replay missed days."""
    with stack.db.write():
        rows = entries(stack)
        changed = False
        for t in rows:
            if t["status"] != "active" or not t["at"]:
                continue
            at = datetime.fromisoformat(t["at"])
            sent = False
            if t.get("reminder"):
                r = stack.db.query_one("SELECT sent,cancelled_at FROM reminders WHERE id=? AND world_id=?",
                                       (t["reminder"], stack.world_id))
                if not r or r["cancelled_at"]:
                    t["status"] = "cancelled"
                    changed = True
                    continue
                sent = bool(r["sent"])
            if at <= now and t["kind"] in DEVICE and t["repeat"] == "once" and t["device"] in ("pending","failed"):
                t["device"] = "expired"
                changed = True
            if not sent and (t["kind"] in VOICE or at > now or t["kind"] not in DEVICE):
                continue
            later = _advance(at, t["repeat"], now)
            if later:
                t.update(at=later.isoformat(), revision=t["revision"] + 1)
                _schedule(stack, t, conversation, now)
            else:
                t["status"] = "done" if sent else "elapsed"
            changed = True
        if changed:
            save(stack, rows)


def _authorize(v, text, old, settings):
    if not getattr(settings, "day_assistant_enabled", True):
        raise ValueError("对话事务助手已关闭")
    if len(v.quote.strip()) < 2 or v.quote not in text:
        raise ValueError("请引用这次他本人说的话")
    if v.action == "cancel":
        if not re.search(r"不用|取消|别|不要|删|不做|算了|不需要", v.quote):
            raise ValueError("没有明确取消依据")
        return
    if v.action == "done":
        if not re.search(r"完成|做完|好了|搞定|结束|办完|打勾|已[经好]|打卡", v.quote):
            raise ValueError("请核实是否已完成")
        return
    if v.action == "edit" and not re.search(r"改|延|推迟|提前|挪|换|移到|调整|晚点|顺延", v.quote):
        raise ValueError("请说明如何修改")
    if v.action == "draft":
        if not re.search(r"提取|整理|列出|待办|清单|记下|帮我记", v.quote):
            raise ValueError("仅按要求从资料整理草稿")
        return
    if v.action == "activate":
        raise ValueError("草稿请在事务页核对后启用")
    if v.kind == "thought":
        return
    if v.kind == "todo":
        if not settings.day_infer_enabled and not re.search("待办|记下|帮我记|清单", v.quote):
            raise ValueError("已关闭自动记待办")
        if re.search(r"也许|可能|假如|如果|比如|不一定|还没定|要不要|暂时不|取消|不用记", v.quote):
            raise ValueError("未确定的计划不自动记下")
        return
    if v.kind == "reminder" and re.search("只提醒|不用闹钟|不要闹钟|只发消息", text) and not denied_reminder(text):
        if re.search(ASK,v.quote) and v.repeat == "once":
            return
    if denied_reminder(text) or re.search(DENY, text):
        raise ValueError("有否定或假设，先确认")
    if old and old["kind"] == v.kind and v.action == "edit":
        if v.repeat != old["repeat"] and v.repeat != "once" and not re.search(REPEAT, v.quote):
            raise ValueError("缺少重复要求")
        return
    wake = re.search(WAKE, v.quote)
    if v.kind == "wake" and (not wake or re.search("只用|只要|只发|只提醒|不用闹钟", text)):
        raise ValueError("没有明确的叫醒委托")
    if v.kind == "alarm" and not (re.search(ALARM, v.quote) and re.search("定|设|开|加|来个|帮我", v.quote)):
        raise ValueError("没有要求设闹钟")
    if v.kind == "timer" and not re.search(r"(?:设|定|来|开|帮我).{0,10}(?:倒计时|计时器)|帮我计时|开始计时|倒计时\s*[一二两三四五六七八九十\d]", v.quote):
        raise ValueError("没有要求计时")
    if v.kind == "reminder" and not re.search(ASK, v.quote):
        raise ValueError("没有提醒委托")
    if v.repeat != "once" and not re.search(REPEAT, v.quote):
        raise ValueError("缺少重复要求")


def apply(stack, conversation, v, now, *, text="", source="", manual=False):
    if v.action == "list":
        return brief(stack, now, 60)
    with stack.db.write():
        rows = entries(stack)
        old = next((r for r in rows if r["id"] == v.id), None)
        creating = v.action in ("add", "draft")
        if not creating and (not old or old["status"] not in ("draft","active")
                             or (v.revision and old["revision"] != v.revision)):
            raise ValueError("事项已变化，请刷新后重试")
        if creating and not manual and v.action == "add" and re.search(r"截图|图片|文件|文档|附件", text) and re.search(r"提取|整理|列出|清单",text):
            v = v.model_copy(update={"action":"draft"})
        if not manual:
            _authorize(v, text, old, stack.settings)
        if creating:
            token = hashlib.sha256(json.dumps([source or text, v.kind, v.title, v.at, v.repeat, v.action],
                                               ensure_ascii=False).encode()).hexdigest()
            for r in rows:
                if (source and r["operation"] == token) or (r["status"] == "active" and
                        (r["title"], r["kind"], r["at"], r["repeat"]) == (v.title, v.kind, v.at, v.repeat)):
                    return r
        elif old.get("reminder"):
            stack.db.execute("UPDATE reminders SET cancelled_at=? WHERE world_id=? AND id=? AND sent=0 AND cancelled_at=''",
                             (now.isoformat(), stack.world_id, old["reminder"]))
        warning = bool(old and (old["device"] in ("requested","confirmed") or old.get("check_clock")))
        if v.action in ("done", "cancel"):
            old.update(status="done" if v.action == "done" else "cancelled",
                       check_clock=warning, updated=now.isoformat(), revision=old["revision"]+1)
            if v.action == "done" and old["kind"] == "todo" and old["repeat"] != "once":
                at = datetime.fromisoformat(old["at"])
                old.update(at=_advance(at, old["repeat"], max(at, now)).isoformat(), status="active")
            save(stack, rows)
            return old
        if not v.title.strip():
            raise ValueError("需要事项内容")
        at = datetime.fromisoformat(v.at) if v.at else None
        if at and at.tzinfo is None:
            raise ValueError("时间需要时区")
        if at:
            at = at.astimezone(now.tzinfo)
        if v.action != "draft":
            if (v.kind in VOICE | DEVICE or v.repeat != "once") and (not at or at <= now):
                raise ValueError("请明确未来时间")
            if v.kind == "timer" and (v.repeat != "once" or (at-now).total_seconds() > 86400):
                raise ValueError("倒计时仅支持一天内单次")
            if v.kind in ("alarm","wake") and (at.second or at.microsecond):
                raise ValueError("闹钟请精确到分钟")
            if v.repeat == "weekdays":
                at = _advance(at, v.repeat, now)
        row = dict(id=uuid.uuid4().hex[:12] if creating else old["id"],
                   operation=token if creating else old["operation"], revision=1 if creating else old["revision"]+1,
                   title=v.title.strip(), owner=v.owner, kind=v.kind, repeat=v.repeat,
                   at=at.isoformat() if at else "", updated=now.isoformat(),
                   device="pending" if v.kind in DEVICE and v.action != "draft" else "",
                   check_clock=warning, quote=v.quote if not manual else (old or {}).get("quote",""),
                   punctual=v.kind == "wake" or (v.punctual if manual else explicit_wakeup(v.quote)),
                   status="draft" if v.action == "draft" or (not creating and old["status"] == "draft"
                              and v.action != "activate") else "active")
        if row["status"] == "draft":
            row["device"] = ""
        _schedule(stack, row, conversation, now)
        if creating:
            rows.insert(0, row)
        else:
            old.clear()
            old.update(row)
        save(stack, rows)
        return row


def dispatch(stack, uid, revision, state, now):
    with stack.db.write():
        rows = entries(stack)
        row = next((r for r in rows if r["id"] == uid and r["revision"] == revision), None)
        if not row:
            raise ValueError("事项已变更")
        if state == "checked" and row.get("check_clock"):
            row["check_clock"] = False
        elif (row["status"] != "active" or row["kind"] not in DEVICE or
              datetime.fromisoformat(row["at"]) <= now or
              state not in {"pending": ("requested",), "requested": ("confirmed","failed"),
                            "failed": ("requested",)}.get(row["device"], ())):
            raise ValueError("已处理、过期或已取消")
        else:
            row["device"] = state
        row["revision"] += 1
        save(stack, rows)
        return row
