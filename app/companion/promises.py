"""Delivered commitments live on her desk. Only the existing contact lane may speak."""
import re
from datetime import datetime, timedelta

from app.companion import desk

_NUM = r"(?:\d{1,3}|[一二两三四五六七八九十]{1,3})"
_WAIT = re.compile(rf"(?:再等(?:我)?|等我)(?:一?小?会儿?|一下|一阵|(?P<n>{_NUM})分钟)(?:啊|吧|哦)?$")
_WAIT_FOLLOW = re.compile(r"^(?:我(?:先|再|把|这|马上|就)|(?:画|接|收|写|看|读|忙|做|练|弄|吃|跑|弹|整理)完)")
_TELL = r"(?:再|就|会|我|来|跟你|和你|回来|给你)*(?:告诉你|找你|跟你说|和你说|回你|发给你|给你看|给你发|说一声)"
_AFTER = re.compile(rf"(?:(?P<min>{_NUM})分钟[以后之]*|(?P<h>\d{{1,2}})[:：](?P<m>\d{{2}})|"
                    rf"(?P<read>查完|查到后?|看完资料|看完这篇)|(?P<back>等你回来|你回来后)|"
                    rf"(?P<phase>下课后?|练完琴|忙完后?)|一会儿?|待会儿?|稍后)[，,、… ]*{_TELL}")
_DENY = re.compile(r"[？?「」“”]|假如|要是|如果|不用|不必|不想|不打算|不能|不要|不会|别等|比如|举例|他说|她说|可能|说过|开玩笑|才怪|没说|没答应|不等|你说")


def _minutes(s):
    if not s:
        return 3
    for i, digit in enumerate("零一二三四五六七八九"):
        s = s.replace(digit, str(i))
    s = s.replace("两", "2")
    if re.fullmatch(r"\d?十\d?", s):
        a, b = s.split("十")
        return int(a or 1) * 10 + int(b or 0)
    return int(s) if s.isdecimal() else 0


def parse(text, now):
    if re.search(r"比如|举例|[「」“”]|假设|开玩笑|才怪|复述", text):
        return
    for line in re.split(r"[。！!\n；;]", text):
        quote = re.sub(r"（[^（）]*）", "", line).strip(" …～~")
        if not quote or len(quote) > 180 or _DENY.search(quote):
            continue
        if re.search(r"你(?:也|再|就)?(?:查完|下课|忙完|看完)|(?:下周|后天|昨天)|(?:不|还没)查", quote):
            continue
        m = _AFTER.search(quote)
        if not m:
            parts = [p.strip(" …") for p in re.split(r"[，,…]+", quote) if p.strip()]
            wait = _WAIT.fullmatch(parts[-1]) if parts else None
            if (not wait and len(parts) > 1 and _WAIT_FOLLOW.match(parts[-1])
                    and not re.search("先走|自己去|先去吧|不去|改天", parts[-1])):
                wait = _WAIT.fullmatch(parts[-2])
            if not wait:
                continue
            minutes = _minutes(wait["n"])
        elif m["h"]:
            if int(m["h"]) >= 24 or int(m["m"]) >= 60:
                continue
            at = now.replace(hour=int(m["h"]), minute=int(m["m"]), second=0, microsecond=0)
            if at <= now or "明天" in quote:
                at += timedelta(days=1)
            return quote, "time", at
        elif m["read"] or m["back"] or m["phase"]:
            event = "reading" if m["read"] else "return" if m["back"] else "phase"
            return quote, event, now + timedelta(minutes={"reading": 15, "return": 720, "phase": 180}[event])
        else:
            minutes = _minutes(m["min"])
        if 1 <= minutes <= 720:
            return quote, "time", now + timedelta(minutes=minutes)


def capture(stack, conversation, text, now, source, receipts=(), *, proposal=None, user_id=None):
    """Only acknowledged words. Attach to a thought created by this very turn if possible."""
    if not source or not getattr(stack.settings, "day_assistant_enabled", True):
        return
    match = parse(text, now)
    if not match and isinstance(proposal, dict):
        words, mins = proposal.get("words"), proposal.get("minutes")
        if (isinstance(words, str) and 3 <= len(words) <= 120 and words in text
                and type(mins) is int and 1 <= mins <= 720 and not _DENY.search(text)
                and re.search("等我|等一下|回头|稍等|一会儿|过会|晚点|待会|过一阵", words)
                and re.search("找你|回你|给你|跟你|告诉你|等我|和你说", words)):
            match = words, "time", now + timedelta(minutes=mins)
    if not match:
        return
    quote, event, at = match
    readings = {r["reading_id"] for r in receipts if r.get("ok") and r.get("reading_id")}
    reading_id = next(iter(readings)) if len(readings) == 1 and event == "reading" else None
    ids = {r["thought_id"] for r in receipts if r.get("ok") and r.get("thought_id")}
    with stack.db.write():
        rows = desk.entries(stack)
        for row in rows:
            p = row.get("promise") or {}
            if p.get("conversation") == conversation and (p["source"] == source or
                    (row["status"] == "active" and p["words"] == quote and p.get("reading_id") == reading_id
                     and p["event"] == event and (event != "time" or row["at"] == at.isoformat()))):
                return row
        found = [r for r in rows if r["id"] in ids and r["kind"] == "thought" and r["owner"] == "her"
                 and r["status"] == "active" and r["repeat"] == "once" and not r.get("promise")]
        if len(found) == 1:
            row = found[0]
        else:
            v = desk.Entry(action="add", title=quote, owner="her", kind="thought", at=at.isoformat())
            saved = desk.apply(stack, conversation, v, now, source=f"reply:{conversation}:{source}", manual=True)
            rows = desk.entries(stack)
            row = next(r for r in rows if r["id"] == saved["id"])
            if row.get("promise") or row["owner"] != "her" or row["status"] != "active":
                return
        row.update(at=at.isoformat(), revision=row["revision"]+1, updated=now.isoformat(),
                   promise=dict(source=source, words=quote, conversation=conversation, event=event,
                                start=now.isoformat(), phase=stack.role_snapshot(now).key,
                                user_id=user_id if type(user_id) is int and user_id > 0 else None,
                                reading_id=reading_id, receipt="等待跟进"))
        desk.save(stack, rows)
        return row


def _pending(row):
    return row.get("promise") and row["status"] == "active" and not row["promise"].get("sending")


def reading_finished(stack, uid, reading_id, now):
    if not uid or not reading_id:
        return
    with stack.db.write():
        rows = desk.entries(stack)
        for row in rows:
            if (row["id"] == uid and _pending(row) and row["promise"]["event"] == "reading"
                    and not row["promise"]["reading_id"] and not row["promise"].get("manual")):
                row["promise"].update(reading_id=reading_id, receipt="阅读有结果，尚未答复")
                row.update(revision=row["revision"]+1, updated=now.isoformat())
                desk.save(stack, rows)
                return


def due(stack, conversation, now, *, include_future=False):
    if not getattr(stack.settings, "day_assistant_enabled", True):
        return
    for row in sorted((r for r in desk.entries(stack) if _pending(r)), key=lambda r:r["at"]):
        p = row["promise"]
        if p["conversation"] != conversation:
            continue
        event = p["event"]
        ready = bool(p["reading_id"])
        if event == "return":
            pos = stack.role_snapshot(now).scene.get("user_position") or {}
            ready = bool(pos.get("location") in ("玄关", "同一房间", "身旁")
                         and pos.get("conversation") == conversation and pos.get("at", "") > p["start"])
        elif event == "phase":
            role = stack.role_snapshot(now)
            ready = role.key != p["phase"] and role.availability in ("free", "break")
        if not include_future and now < datetime.fromisoformat(row["at"]) and (not ready or p.get("postponed")):
            continue
        evidence = ""
        if p["reading_id"]:
            from app.companion.reading_records import normalize_reading_record
            raw = stack.db.query_one("SELECT * FROM companion_readings WHERE world_id=? AND id=?",
                                     (stack.world_id, p["reading_id"]))
            if raw:
                record = normalize_reading_record(raw)
                evidence = record["original_text"][:600]
        topic = ""
        if p.get("user_id"):
            topic = stack.db.scalar("SELECT substr(content,1,120) FROM messages WHERE world_id=? "
                                    "AND conversation_id=? AND id=? AND role='user'",
                                    (stack.world_id, conversation, p["user_id"])) or ""
        return dict(id=row["id"], revision=row["revision"], words=p["words"], since=p["start"],
                    check_at=row["at"], topic=topic, purpose=row["title"],
                    event=event, occurred=ready if event != "time" else now >= datetime.fromisoformat(row["at"]),
                    evidence=evidence)


def _item(rows, ref):
    return next((r for r in rows if r["id"] == ref["id"] and r["revision"] == ref["revision"]
                 and r["status"] == "active" and r.get("promise")), None)


def valid(stack, ref, token):
    row = _item(desk.entries(stack), ref)
    return bool(row and row["promise"].get("sending") in (None, token)
                and getattr(stack.settings, "day_assistant_enabled", True))


def reserve(stack, ref, token):
    rows = desk.entries(stack)
    row = _item(rows, ref)
    if not row or not _pending(row):
        raise ValueError("承诺已改动")
    row["promise"].update(sending=token, receipt="正在投递，未确认前不重发")
    desk.save(stack, rows)


def settle(stack, ref, now, *, token=None, status="", resolution="", retry=None):
    """Use the caller's transaction so the attempt and the daybook cannot disagree."""
    rows = desk.entries(stack)
    row = _item(rows, ref)
    if not row or row["promise"].get("sending") != token:
        return
    p = row["promise"]
    if status in {"unknown", "partial"}:
        p.update(receipt="送达不确定，请核对后手动完成或改期")
    else:
        p.pop("sending", None)
        if status == "confirmed" and resolution in {"result", "explain"}:
            row["status"] = "done"
            from app.companion import affairs
            affairs.close_related(stack, row, now, "承诺已有交代")
            p.update(receipt="结果已送达" if resolution == "result" else "已送达无法完成的说明", attempt=token)
        else:
            p.update(receipt="已延期" if not status else "尚未送达，稍后再判断", postponed=True)
            p["checks"] = p.get("checks", 0) + 1
            delay = min(180, 5 * 2 ** min(6, p["checks"] - 1))
            row["at"] = max(now + timedelta(minutes=1), retry or now + timedelta(minutes=delay)).isoformat()
    row.update(revision=row["revision"]+1, updated=now.isoformat())
    desk.save(stack, rows)

