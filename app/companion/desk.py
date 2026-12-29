"""One personal desk, with explicit user authority for all timed side effects."""
import hashlib
import json
import re
import uuid
from datetime import datetime, timedelta
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field

from app.companion import affairs
from app.life.plans import add_reminder, denied_reminder, explicit_wakeup
from app.life.reminder_delivery import PENDING, attempted_at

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
    title: str = Field("", max_length=200)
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
    affairs.changed(stack.db, stack.world_id)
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
    return [{**{k: t[k] for k in ("id","title","kind","owner","at","repeat","status","device","revision")},
             **({"promised": t["promise"]["event"]} if t.get("promise") else {})}
            for t in rows[:limit]]


def trigger(stack, now):
    return [[t["id"], t["revision"]] for t in entries(stack)
            if t["status"] == "active" and t["kind"] in {"thought", "todo"}
            and ((not t.get("promise") and (not t["at"] or datetime.fromisoformat(t["at"]) <= now))
                 or ((p := t.get("promise")) and p["event"] == "reading" and not p.get("manual")
                     and not p.get("reading_id") and not p.get("sending") and not p.get("checks")))]


def close_thought(stack, uid, now, status):
    with stack.db.write():
        rows = entries(stack)
        for t in rows:
            if t["id"] == uid and not t.get("promise") and t["kind"] == "thought" and t["status"] == "active":
                t.update(status=status, updated=now.isoformat(), revision=t["revision"] + 1)
                affairs.close_related(stack, t, now, "念头已放下")
                save(stack, rows)
                return True
    return False


def _advance(at, repeat, now):
    if repeat == "once":
        return None
    while at <= now or (repeat == "weekdays" and at.weekday() > 4):
        at += timedelta(days=7 if repeat == "weekly" else 1)
    return at


def _timezone(stack):
    return getattr(getattr(stack, "settings", None), "timezone", "Asia/Shanghai")


def _schedule(stack, t, conversation, now):
    if t["kind"] in VOICE and t["status"] == "active":
        t["reminder"] = add_reminder(stack.db, stack.world_id, conversation, datetime.fromisoformat(t["at"]),
                                     t["title"], now=now, wake=t["punctual"],
                                     timezone=_timezone(stack))


def release_reminder(stack, rows, item, now):
    """Identical deliveries may share a queue row. Only its last owner can cancel it."""
    key = item["reminder"]
    remaining = [other for other in rows if other["id"] != item["id"] and other["status"] == "active"
                 and other.get("reminder") == key]
    if remaining:
        stack.db.set_meta(f"reminder:wake:{key}", "1" if any(t["punctual"] for t in remaining) else "0")
        return
    stack.db.execute("UPDATE reminders SET cancelled_at=? WHERE world_id=? AND id=? AND sent=0 AND cancelled_at=''",
                     (now.isoformat(), stack.world_id, key))


def reconcile(stack, conversation, now):
    """Advance only after the reminder worker has settled delivery. Never replay missed days."""
    with stack.db.write():
        rows = entries(stack)
        changed = False
        for t in rows:
            if t["status"] != "active" or not t["at"]:
                continue
            # ISO offsets lose DST rules. Reattach the configured clock zone before advancing.
            zone = ZoneInfo(t.get("timezone") or _timezone(stack))
            at = datetime.fromisoformat(t["at"]).astimezone(zone)
            sent = False
            attempted = None
            if t.get("reminder"):
                r = stack.db.query_one("SELECT sent,cancelled_at FROM reminders WHERE id=? AND world_id=?",
                                       (t["reminder"], stack.world_id))
                if not r or r["cancelled_at"]:
                    t.update(status="cancelled", updated=now.isoformat(), revision=t["revision"] + 1,
                             check_clock=t.get("check_clock") or t.get("device") in ("requested", "confirmed"))
                    affairs.close_related(stack, t, now, "旧提醒已取消")
                    changed = True
                    continue
                sent = bool(r["sent"])
                if not sent:
                    attempted = attempted_at(stack.db, t["reminder"])
            if at <= now and t["kind"] in DEVICE and t["repeat"] == "once" and t["device"] in ("pending","failed"):
                t["device"] = "expired"
                changed = True
            if not sent and not attempted and (t["kind"] in VOICE or at > now or t["kind"] not in DEVICE):
                continue
            cutoff = now
            if attempted:
                # A restart after yesterday's attempt can still deliver today's occurrence.
                midnight = now.astimezone(zone).replace(hour=0, minute=0, second=0, microsecond=0)
                cutoff = max(at, attempted, midnight - timedelta(microseconds=1))
            later = _advance(at, t["repeat"], cutoff)
            if later:
                t.update(at=later.isoformat(), revision=t["revision"] + 1)
                _schedule(stack, t, conversation, now)
            else:
                t.update(status="done" if sent else "elapsed", updated=now.isoformat(),
                         revision=t["revision"] + 1,
                         settlement="已提醒" if sent else "送达未确认" if attempted else "已到时")
            changed = True
        if changed:
            save(stack, rows)


def _authorize(v, text, old, settings):
    if not getattr(settings, "day_assistant_enabled", True):
        raise ValueError("对话事务助手已关闭")
    if len(v.quote.strip()) < 2 or v.quote not in text:
        raise ValueError("请引用这次他本人说的话")
    if v.action in ("cancel", "done", "edit"):
        if re.search(r"假如|如果|要是|比如|举例|他说|她说|朋友说|[「」“”\"？?]|还没|没有.{0,4}(完成|取消|结束)|"
                     r"(?:别|勿|不(?:用|想|要|是)?)(?:再)?(?:取消|改期|推迟|延后|改到)|没(?:有)?(?:考完|交完|做完|办完)|"
                     r"等.{0,8}(?:完成|结束|考完|做完)|(?:明天|打算|准备|计划).{0,6}(?:完成|结束|考完|做完)", text):
            raise ValueError("操作依据不够明确，先确认")
        if v.action == "done" and re.search(r"没|尚未|别|不要|不算|打算|准备|如果|之后|以后", v.quote):
            raise ValueError("尚不能确认完成")
        if v.action == "cancel" and re.search(r"别问|不用问|不想说|别再提", v.quote) and "取消" not in v.quote:
            raise ValueError("停止追问不等于取消委托")
    if v.action == "cancel":
        if not re.search(r"不用|取消|别|不要|删|不做|算了|不需要", v.quote):
            raise ValueError("没有明确取消依据")
        return
    if v.action == "done":
        if not re.search(r"完成|做完|考完|交完|交了|好了|搞定|结束|办完|打勾|打卡|已提交", v.quote):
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
    if (v.kind == "reminder" and re.search("只提醒|不用闹钟|不要闹钟|只发消息", text)
            and not denied_reminder(text) and re.search(ASK, v.quote) and v.repeat == "once"):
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
        if not creating and old["status"] == "draft" and v.action not in ("edit", "activate", "cancel"):
            raise ValueError("草稿只能编辑、启用或取消")
        if v.action == "activate" and old["status"] != "draft":
            raise ValueError("只能启用已核对的草稿")
        if not creating and not manual and not v.revision and (source or len([
                t for t in rows if t["status"] == "active"]) > 1):
            raise ValueError("需要当前事项版本 revision，请先查看清单")
        if creating and not manual and v.action == "add" and re.search(r"截图|图片|文件|文档|附件", text) and re.search(r"提取|整理|列出|清单",text):
            v = v.model_copy(update={"action":"draft"})
        if not manual:
            _authorize(v, text, old, stack.settings)
        at = datetime.fromisoformat(v.at) if v.at and v.action not in ("done", "cancel") else None
        if at and at.tzinfo is None:
            raise ValueError("时间需要时区")
        if at:
            at = at.astimezone(ZoneInfo(_timezone(stack)))
        if creating:
            token = hashlib.sha256(json.dumps([source or text, v.kind, v.title, v.at, v.repeat, v.action],
                                               ensure_ascii=False).encode()).hexdigest()
            canonical_at = at.isoformat() if at else ""
            for r in rows:
                if (source and r["operation"] == token) or (r["status"] == "active" and
                        (r["title"], r["kind"], r["at"], r["repeat"]) == (v.title, v.kind, canonical_at, v.repeat)):
                    return r
        elif old.get("reminder"):
            release_reminder(stack, rows, old, now)
        warning = bool(old and (old["device"] in ("requested","confirmed") or old.get("check_clock")))
        if v.action in ("done", "cancel"):
            if old["status"] == "active":
                affairs.close_related(stack, old, now, "事项已完成" if v.action == "done" else "事项已取消")
                affairs.sync_reminder(stack, rows, old, None, now)
                affairs.settle_plans(stack, old, "done" if v.action == "done" else "cancelled", now)
            if old.get("promise"):
                old["promise"].update(receipt="手动完成" if v.action == "done" else "已取消")
            old.update(status="done" if v.action == "done" else "cancelled",
                       check_clock=warning, updated=now.isoformat(), revision=old["revision"]+1)
            if v.action == "done" and old["kind"] == "todo" and old["repeat"] != "once":
                at = datetime.fromisoformat(old["at"]).astimezone(ZoneInfo(old.get("timezone") or _timezone(stack)))
                old.update(at=_advance(at, old["repeat"], max(at, now)).isoformat(), status="active")
            save(stack, rows)
            return old
        if not v.title.strip():
            raise ValueError("需要事项内容")
        draft = v.action == "draft" or (not creating and old["status"] == "draft" and v.action != "activate")
        if not draft:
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
                   device="pending" if v.kind in DEVICE and not draft else "",
                   check_clock=warning, quote=v.quote if not manual else (old or {}).get("quote",""),
                   punctual=v.kind == "wake" or (v.punctual if manual else explicit_wakeup(v.quote)),
                   status="draft" if draft else "active")
        if v.repeat != "once":
            row["timezone"] = _timezone(stack)
        if old and not creating:
            if old.get("promise"):
                if v.kind != "thought" or v.owner != "her" or not at or at <= now or v.repeat != "once":
                    raise ValueError("答应你的事只能改到未来时间，保留睦的单次念头")
                row["promise"] = {**old["promise"], "postponed": True, "manual": True, "receipt": "已改期"}
                row["promise"].pop("sending", None)
            row["links"] = old.get("links", [])
            if any(not link.get("closed") and link["kind"] == "reminder" for link in row["links"]):
                if not at or row["kind"] != "todo" or row["repeat"] != "once" or row["title"] != old["title"]:
                    raise ValueError("请先解除提醒关联")
                if row["at"] != old["at"]:
                    affairs.sync_reminder(stack, rows, old, at, now)
            if any(not link.get("closed") and link["kind"] == "plan" for link in row["links"]) and (
                    row["kind"] != "todo" or row["repeat"] != "once" or row["title"] != old["title"]):
                raise ValueError("先解除计划关联，再改成另一件事")
            if old["status"] == "active" and (row["at"], row["title"], row["kind"]) != (
                    old["at"], old["title"], old["kind"]):
                affairs.close_related(stack, old, now, "事项已改期或更改")
            row["sources"] = old.get("sources", [])
        if not manual:
            row.setdefault("sources", []).extend(affairs.source(stack, conversation, source, v.quote))
        _schedule(stack, row, conversation, now)
        if creating:
            rows.insert(0, row)
        else:
            old.clear()
            old.update(row)
        save(stack, rows)
        return row


def cancel_reminder(stack, conversation, reminder_id, now):
    """One cancellation, whether requested via the old reminder page or the agent tool."""
    with stack.db.write():
        row = stack.db.query_one("SELECT id FROM reminders r WHERE world_id=? AND conversation_id=? "
                                 f"AND id=? AND {PENDING}",
                                 (stack.world_id, conversation, reminder_id))
        if not row:
            return False
        owners = [t for t in entries(stack) if t.get("reminder") == reminder_id and t["status"] == "active"]
        if len(owners) > 1:
            raise ValueError("多项委托共用这次提醒，请在事务页选择具体事项")
        if owners:
            linked = owners[0]
            apply(stack, conversation, Entry(id=linked["id"], revision=linked["revision"], action="cancel"),
                  now, manual=True)
        else:
            stack.db.execute("UPDATE reminders SET cancelled_at=? WHERE id=? AND world_id=?",
                             (now.isoformat(), reminder_id, stack.world_id))
            affairs.changed(stack.db, stack.world_id)
        return True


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
