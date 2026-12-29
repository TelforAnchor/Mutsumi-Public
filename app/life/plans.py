"""计划与提醒：他说过的计划、她答应提醒的事。

计划和"她的生活线"是两回事：生活线是她自己的日常，计划是**他**要完成的事，
她负责陪着、隔一阵问一句进度。提醒则是明确到点的承诺，不受主动消息门槛限制。
"""

from __future__ import annotations

import json
import re
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from app.core.logging import get_logger
from app.life.facts import aware
from app.life.plan_lifecycle import normalized_title, record_change, transition_time
from app.life.reminder_delivery import PENDING
from app.life.time import local_time
from app.memory.db import Database

log = get_logger("life.plans")

DEFAULT_CADENCE_HOURS = 24


@dataclass
class Plan:
    id: int
    world_id: str
    title: str
    detail: str
    steps: list[str]
    status: str
    check_at: str
    cadence_hours: int
    created_at: str
    updated_at: str
    revision: int = 0
    completed_at: str = ""
    check_enabled: bool = True

    def progress_line(self) -> str:
        total = len(self.steps)
        if total == 0:
            return self.title
        return f"{self.title}（{total} 步）"


@dataclass
class Reminder:
    id: int
    world_id: str
    conversation_id: str
    at: str
    text: str
    sent: bool
    created_at: str
    plan_id: int | None = None


def _parse_steps(raw: Any) -> list[str]:
    try:
        value = json.loads(raw or "[]")
    except (TypeError, ValueError):
        return []
    return [str(item) for item in value] if isinstance(value, list) else []


def _row_to_plan(row: Any) -> Plan:
    return Plan(
        id=int(row["id"]),
        world_id=str(row["world_id"]),
        title=str(row["title"]),
        detail=str(row["detail"]),
        steps=_parse_steps(row["steps_json"]),
        status=str(row["status"]),
        check_at=str(row["check_at"]),
        cadence_hours=int(row["cadence_hours"]),
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
        revision=int(row["revision"]),
        completed_at=str(row["completed_at"]),
        check_enabled=bool(row["check_enabled"]),
    )


# ------------------------------------------------------------------ 计划


def add_plan(
    db: Database,
    world_id: str,
    title: str,
    *,
    detail: str = "",
    steps: list[str] | None = None,
    due_at: datetime | None = None,
    cadence_hours: int = DEFAULT_CADENCE_HOURS,
    now: datetime | None = None,
) -> int | None:
    cleaned = str(title or "").strip()[:120]
    if not cleaned:
        return None
    for existing in db.query("SELECT id,title FROM plans WHERE world_id=? ORDER BY id DESC", (world_id,)):
        if normalized_title(existing["title"]) == normalized_title(cleaned):
            return int(existing["id"])
    moment = local_time(now)
    check = due_at or (moment + timedelta(hours=max(1, int(cadence_hours))))
    iso = moment.isoformat(timespec="seconds")
    cursor = db.execute(
        "INSERT INTO plans(world_id, title, detail, steps_json, status, check_at,"
        " cadence_hours, created_at, updated_at) VALUES(?,?,?,?, 'active', ?,?,?,?)",
        (
            world_id,
            cleaned,
            str(detail or "")[:400],
            json.dumps([str(item)[:120] for item in (steps or [])], ensure_ascii=False),
            check.isoformat(timespec="seconds"),
            max(1, int(cadence_hours)),
            iso,
            iso,
        ),
    )
    return int(cursor.lastrowid or 0)


def list_plans(db: Database, world_id: str, *, include_done: bool = False) -> list[Plan]:
    clause = "" if include_done else " AND status = 'active'"
    rows = db.query(
        f"SELECT * FROM plans WHERE world_id = ?{clause} ORDER BY status, check_at, id",
        (world_id,),
    )
    return [_row_to_plan(row) for row in rows]


def update_plan(
    db: Database, plan_id: int, *, title: str | None = None, steps: list[str] | None = None,
    status: str | None = None, check_at: str | None = None, cadence_hours: int | None = None,
    check_enabled: bool | None = None, source_ref: str = "web", quote: str = "",
    operation_id: str = "", expected_revision: int | None = None, now: datetime | None = None,
) -> bool:
    updates: dict[str, Any] = {}
    if title is not None and str(title).strip():
        updates["title"] = str(title).strip()[:120]
    if steps is not None:
        updates["steps_json"] = json.dumps([str(item)[:120] for item in steps], ensure_ascii=False)
    if status in {"active", "done", "paused", "cancelled"}:
        updates["status"] = status
        updates["completed_at"] = transition_time(now) if status in {"done", "cancelled"} else ""
        if status == "active" and not check_at:
            updates["check_at"] = (local_time(now) + timedelta(hours=cadence_hours or 24)).isoformat(timespec="seconds")
        if status == "active" and check_enabled is None:
            updates["check_enabled"] = 1
    if check_enabled is not None:
        updates["check_enabled"] = int(check_enabled)
    if check_at:
        updates["check_at"] = check_at
    if cadence_hours is not None:
        updates["cadence_hours"] = max(1, int(cadence_hours))
    if not updates:
        return False
    with db.write():
        row = db.query_one("SELECT * FROM plans WHERE id=?", (plan_id,))
        if row is None:
            return False
        if operation_id and db.query_one("SELECT id FROM plan_events WHERE operation_id=?", (operation_id,)):
            return True
        if expected_revision is not None and row["revision"] != expected_revision:
            raise ValueError("计划已更新，请刷新后再操作")
        updates["updated_at"] = transition_time(now)
        updates["revision"] = int(row["revision"]) + 1
        assignments = ", ".join(f"{key} = ?" for key in updates)
        db.execute(f"UPDATE plans SET {assignments} WHERE id = ?", [*updates.values(), plan_id])
        after = dict(db.query_one("SELECT * FROM plans WHERE id=?", (plan_id,)))
        if after["status"] != "active" or not after["check_enabled"]:
            db.execute("UPDATE reminders SET cancelled_at=? WHERE plan_id=? AND world_id=? AND sent=0"
                       " AND cancelled_at=''", (after["updated_at"], plan_id, after["world_id"]))
        if (after["status"] in ("done", "cancelled") and row["status"] != after["status"]
                and not source_ref.startswith("desk:")):
            from app.companion.affairs import plan_ended
            plan_ended(db, after["world_id"], plan_id, after["status"], now or datetime.now().astimezone())
        record_change(db, dict(row), after, source_ref=source_ref, quote=quote,
                      operation_id=operation_id or uuid.uuid4().hex)
        return True


def delete_plan(db: Database, plan_id: int) -> bool:
    cursor = db.execute("DELETE FROM plans WHERE id = ?", (plan_id,))
    return bool(cursor.rowcount)


def due_checks(db: Database, world_id: str, *, now: datetime | None = None) -> list[Plan]:
    rows = db.query(
        "SELECT * FROM plans WHERE world_id = ? AND status = 'active' AND check_enabled=1 AND check_at <= ?"
        " ORDER BY check_at",
        (world_id, local_time(now).isoformat(timespec="seconds")),
    )
    return [_row_to_plan(row) for row in rows]


def mark_checked(db: Database, plan: Plan, *, now: datetime | None = None) -> None:
    moment = now or datetime.now()
    next_at = moment + timedelta(hours=max(1, plan.cadence_hours))
    db.execute(
        "UPDATE plans SET check_at = ?, updated_at = ? WHERE id = ? AND status='active'",
        (next_at.isoformat(timespec="seconds"), moment.isoformat(timespec="seconds"), plan.id),
    )


def plans_context_line(db: Database, world_id: str, *, limit: int = 3) -> str:
    plans = list_plans(db, world_id)[:limit]
    if not plans:
        return ""
    return "；".join(plan.progress_line() for plan in plans)


# ------------------------------------------------------------------ 提醒

_REMIND_RE = re.compile(
    r"(?:提醒(?:一下|下)?我|提醒(?:一下|下)?|(?:叫醒|喊醒|唤醒|叫|喊)我(?:一下|下)?|记得(?:提醒我|叫我))",
)
_CN_DIGITS = {
    "零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
    "五": 5, "六": 6, "七": 7, "八": 8, "九": 9,
}


def _cn_number(token: str) -> int:
    token = token.strip()
    if token.isdigit():
        return int(token)
    if token == "十":
        return 10
    if "十" in token:
        tens, _, ones = token.partition("十")
        value = (_CN_DIGITS.get(tens, 1) if tens else 1) * 10
        return value + (_CN_DIGITS.get(ones, 0) if ones else 0)
    return _CN_DIGITS.get(token, 0)


def parse_reminder(text: str, *, now: datetime | None = None) -> tuple[datetime, str] | None:
    """从“明天下午三点提醒我交稿”里抠出时间与内容。

    支持：今天/明天/后天/大后天 + 上午/下午/晚上 + X点[Y分/半]；
    以及 X分钟后；“提醒我 / 提醒一下 / 叫我 / 记得提醒我”等请求。
    解析不出具体时间就返回 None（宁可不提醒，也不猜错）。
    """
    body = str(text or "")
    if not _REMIND_RE.search(body) or denied_reminder(body):
        return None
    moment = now or datetime.now()
    base_day = moment.date()
    day_offset = 0
    if "大后天" in body:
        day_offset = 3
    elif "后天" in body:
        day_offset = 2
    elif "明天" in body:
        day_offset = 1

    target = base_day + timedelta(days=day_offset)
    hour: int | None = None
    minute = 0

    relative = re.search(r"(\d{1,3})\s*分钟后", body)
    if relative:
        target_dt = moment + timedelta(minutes=int(relative.group(1)))
        return target_dt, _clean_reminder_text(body)

    number = r"(\d{1,2}|[零一二两三四五六七八九十]{1,3})"
    clock = re.search(rf"{number}\s*[点:：]\s*(半|{number})?\s*(分)?", body)
    if clock:
        hour = _cn_number(clock.group(1))
        token = clock.group(2)
        if token == "半":
            minute = 30
        elif token:
            minute = _cn_number(token)
        if any(word in body for word in ("下午", "晚上", "傍晚", "今晚", "夜里")):
            if hour < 12:
                hour += 12
        elif "中午" in body and hour < 11:
            hour += 12
        elif "凌晨" in body and hour == 12:
            hour = 0
    if hour is None or not (0 <= hour <= 23 and 0 <= minute <= 59):
        return None
    when = datetime.combine(target, datetime.min.time()).replace(hour=hour, minute=minute)
    if moment.tzinfo is not None:
        when = when.replace(tzinfo=moment.tzinfo)
    if when <= moment:
        when += timedelta(days=1)
    return when, _clean_reminder_text(body)

def _clean_reminder_text(body: str) -> str:
    text = _REMIND_RE.sub("", body)
    text = re.sub(
        r"(?:今天|明天|大后天|后天)?\s*(?:上午|下午|晚上|傍晚|中午|凌晨)?\s*"
        r"(\d{1,2}|[零一二两三四五六七八九十]{1,3})\s*[点:：]\s*"
        r"(半|\d{1,2}|[零一二两三四五六七八九十]{0,3})?\s*分?\s*",
        "",
        text,
    )
    text = re.sub(r"\d{1,3}\s*分钟后", "", text)
    text = re.sub(r"^(一下|下)\s*", "", text.strip("，。！？、 "))
    text = text.strip("，。！？、 ")
    if explicit_wakeup(body) and text in ("", "准时", "按时", "记得", "务必准时"):
        return "叫醒他" if re.search("叫醒|喊醒|唤醒", body) else "到时间了"
    return text[:120] or "到时间了"


def denied_reminder(request: str) -> bool:
    return bool(re.search(r"(?:别|不必|不用|不要|无需|不需要|不想|不许|取消)[^，。！？；\n]{0,8}"
                          r"(?:提醒|叫我|喊我|叫醒|喊醒|唤醒|吵醒)", request))


def explicit_wakeup(request: str) -> bool:
    """The sleep exception must come from the user's instruction, not a generated label."""
    if re.search(r"(?:别|不必|不用|不要|无需|不需要|不想|不许).{0,8}(?:叫醒|喊醒|唤醒|准时|按时|吵醒|打扰|闹钟)|(?:醒来|睡醒|醒了).{0,6}(?:再|后)", request):
        return False
    return bool(re.search(r"(?:准时|按时|到点就|务必按点|一定要按点).{0,6}(?:叫|喊|提醒|通知)|"
                          r"(?:叫醒|喊醒|唤醒|吵醒)(?:我|一下|$)|(?:提醒我|叫我|喊我).{0,4}起床|"
                          r"(?:提醒|叫我|喊我).{0,25}(?:一定要|记得|务必|要)?准时", request))


def wake_allowed(db, reminder_id):
    return db.get_meta(f"reminder:wake:{reminder_id}") == "1"


def _reminder_times(moment: datetime, timezone: str) -> tuple[str, str]:
    # Keep the legacy display format. The UTC instant also distinguishes repeated DST hours.
    zoned = aware(moment, timezone)
    return (zoned.replace(tzinfo=None).isoformat(timespec="seconds"),
            zoned.astimezone(UTC).isoformat(timespec="seconds"))


def add_reminder(
    db: Database,
    world_id: str,
    conversation_id: str,
    at: datetime,
    text: str,
    *,
    now: datetime | None = None,
    plan_id: int | None = None,
    wake: bool = False,
    timezone: str = "Asia/Shanghai",
) -> int | None:
    cleaned = str(text or "").strip()[:200]
    if not cleaned:
        return None
    wall, instant = _reminder_times(at, timezone)
    with db.write():
        if plan_id is not None and db.query_one(
            "SELECT id FROM plans WHERE id=? AND world_id=? AND status='active' AND check_enabled=1",
            (plan_id, world_id),
        ) is None:
            raise ValueError("关联计划不在当前分区或已结束")
        # Never reinterpret historical rows lacking a UTC marker. Compare their wall time.
        rid = db.scalar(
            "SELECT r.id FROM reminders r LEFT JOIN meta m ON m.key='reminder:utc:' || r.id"
            " WHERE r.world_id=? AND r.conversation_id=? AND r.text=? AND r.sent=0"
            " AND r.cancelled_at='' AND r.plan_id IS ? AND (m.value=? OR (m.value IS NULL AND r.at=?))",
            (world_id, conversation_id, cleaned, plan_id, instant, wall),
        )
        if rid is None:
            rid = db.execute(
                "INSERT INTO reminders(world_id, conversation_id, at, text, sent, created_at,plan_id)"
                " VALUES(?,?,?,?,0,?,?)",
                (world_id, conversation_id, wall, cleaned, local_time(now, timezone).isoformat(timespec="seconds"), plan_id),
            ).lastrowid
            db.set_meta(f"reminder:utc:{rid}", instant)
        if wake:
            db.set_meta(f"reminder:wake:{rid}", "1")
        return int(rid)


def due_reminders(db: Database, *, now: datetime | None = None, owner: tuple[str, str] | None = None,
                  timezone: str = "Asia/Shanghai") -> list[Reminder]:
    scope = " AND r.world_id=? AND r.conversation_id=?" if owner else ""
    wall, instant = _reminder_times(now or datetime.now(UTC), timezone)
    rows = db.query(
        "SELECT r.* FROM reminders r LEFT JOIN plans p ON p.id=r.plan_id AND p.world_id=r.world_id"
        " LEFT JOIN meta m ON m.key='reminder:utc:' || r.id"
        f" WHERE {PENDING} AND (m.value<=? OR (m.value IS NULL AND r.at<=?))"
        f"{scope} AND (r.plan_id IS NULL OR (p.status='active' AND p.check_enabled=1)) ORDER BY r.at",
        (instant, wall, *(owner or ())),
    )
    return [
        Reminder(
            id=int(row["id"]),
            world_id=str(row["world_id"]),
            conversation_id=str(row["conversation_id"]),
            at=str(row["at"]),
            text=str(row["text"]),
            sent=bool(row["sent"]),
            created_at=str(row["created_at"]),
            plan_id=row["plan_id"],
        )
        for row in rows
    ]


def mark_reminder_sent(db: Database, reminder_id: int) -> None:
    db.execute("UPDATE reminders SET sent = 1 WHERE id = ?", (reminder_id,))


def pending_reminders(db: Database, conversation_id: str = "", *, limit: int = 10, world_id: str = "") -> list[Reminder]:
    clause = " AND conversation_id = ?" if conversation_id else ""
    params: list[Any] = [conversation_id] if conversation_id else []
    if world_id:
        clause += " AND world_id = ?"
        params.append(world_id)
    rows = db.query(
        f"SELECT * FROM reminders r WHERE {PENDING}{clause} ORDER BY at LIMIT ?",
        (*params, limit),
    )
    return [
        Reminder(
            id=int(row["id"]),
            world_id=str(row["world_id"]),
            conversation_id=str(row["conversation_id"]),
            at=str(row["at"]),
            text=str(row["text"]),
            sent=bool(row["sent"]),
            created_at=str(row["created_at"]),
            plan_id=row["plan_id"],
        )
        for row in rows
    ]
