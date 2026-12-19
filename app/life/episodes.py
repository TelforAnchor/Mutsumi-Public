"""Short-lived everyday threads. Only settled events can advance a beat."""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta

DOMAINS = {"music", "garden", "school", "neighborhood", "home", "quiet_thought"}
# Only these local summaries leave the message matcher. Never forward quoted chat.
_HINTS = (
    (r"不建议|不喜欢|别再|不要再", "可以先放一放"),
    (r"慢练|慢一点|放慢|降速", "可以放慢速度试试"),
    (r"分段|分开练|拆开练", "可以分段试试"),
    (r"大点的盆|大盆|大一号|大号花盆", "可以考虑大一号的盆"),
    (r"少浇|别浇|不要浇", "先少浇水观察"),
    (r"晒太阳|多晒|挪到窗边", "可以试试窗边的采光"),
    (r"别急|不急|休息|别勉强", "不用急着做完"),
    (r"加油|支持|喜欢|期待|不错|很棒|建议|不妨|试试|可以试", "受到鼓励，可以按自己的节奏尝试"),
)


def _key(stack):
    return f"life:daily_episodes:{stack.world_id}"


def _load(stack, now):
    rows = json.loads(stack.db.get_meta(_key(stack)) or "[]")
    for row in rows:
        if row["status"] == "ongoing":
            age = (now.date() - datetime.fromisoformat(row["created_at"]).date()).days
            row["days_active"] = min(5, age + 1)
            if age >= 5:
                row.update(status="faded", updated_at=now.isoformat())
    return rows


def _save(stack, rows):
    active = [r for r in rows if r["status"] == "ongoing"]
    closed = [r for r in rows if r["status"] != "ongoing"]
    stack.db.set_meta(_key(stack), json.dumps(active + closed[-6:], ensure_ascii=False))


def ongoing(stack, now):
    return [r for r in _load(stack, now) if r["status"] == "ongoing"]


def sync_user_influence(stack, now):
    from app.life.director import _OFFER, _PROMISE

    with stack.db.write():
        rows = _load(stack, now)
        active = [r for r in rows if r["status"] == "ongoing"]
        messages = stack.db.query(
            "SELECT content,epoch FROM messages WHERE world_id=? AND role='user' "
            "AND epoch BETWEEN ? AND ? ORDER BY epoch DESC,id DESC LIMIT 80",
            (stack.world_id, (now - timedelta(hours=24)).timestamp(), now.timestamp()))
        for row in active:
            subject = " ".join(row[key] for key in ("title", "premise", "current_beat", "open_thread"))
            terms = set(re.findall(r"(?=([一-龥]{2}))", subject)) - {
                "今天", "明天", "可以", "一下", "试试", "要不", "看看", "还是", "怎么", "自己", "一个", "建议"}
            for msg in messages:
                if msg["epoch"] < datetime.fromisoformat(row["created_at"]).timestamp():
                    break
                text = msg["content"]
                if _PROMISE.search(text) and _OFFER.search(text):
                    continue
                if not any(term in text for term in terms):
                    continue
                hint = next((summary for pattern, summary in _HINTS if re.search(pattern, text)), "")
                if hint:
                    if hint != row["user_influence"]:
                        row.update(user_influence=hint, updated_at=now.isoformat())
                    break
        if rows:
            _save(stack, rows)
        return active


def proposals(updates, active, unsafe):
    """Validate the optional batch before binding it to accepted phases."""
    if not isinstance(updates, list):
        return {}
    known = {row["id"] for row in active}
    result = {}
    for item in updates:
        if not isinstance(item, dict) or item.get("pending_condition") is not None or item.get("pending_objects"):
            continue
        key = item.get("id") or item.get("episode_id")
        if not isinstance(key, str) or not re.fullmatch(r"[\w-]{1,48}", key):
            continue
        if any(unsafe(value) for value in item.values() if isinstance(value, str)):
            continue
        status = item.get("status", "ongoing")
        if status not in ("ongoing", "done", "faded"):
            continue
        update = {"id": key, "status": status}
        for name, size in (("current_beat", 110), ("open_thread", 80), ("premise", 90), ("title", 28)):
            value = item.get(name)
            if isinstance(value, str):
                update[name] = value.strip()[:size]
        if key not in known:
            domain = item.get("domain")
            if (not isinstance(domain, str) or domain not in DOMAINS or status != "ongoing"
                    or not update.get("title") or not update.get("premise")):
                continue
            update["domain"] = domain
        result[key] = update
    return result


def advance(stack, at, event_id, phase):
    update = phase.get("episode_update")
    if not update:
        return
    rows = _load(stack, at)
    row = next((r for r in rows if r["id"] == update["id"]), None)
    if not row:
        if ("domain" not in update or sum(r["status"] == "ongoing" for r in rows) >= 3
                or any(r["created_at"][:10] == at.date().isoformat() for r in rows)):
            return
        row = {key: update[key] for key in ("id", "title", "domain", "premise")}
        row.update(created_at=at.isoformat(), days_active=1, user_influence="", status="ongoing")
        rows.append(row)
    if row["status"] != "ongoing" or row.get("last_event_id", 0) >= event_id:
        return
    row.update(updated_at=at.isoformat(), last_event_id=event_id,
               current_beat=update.get("current_beat") or phase["director_detail"],
               open_thread=update.get("open_thread", phase.get("micro_hook", "")),
               status=update["status"])
    _save(stack, rows)
