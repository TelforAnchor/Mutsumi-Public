"""用户刚说要去做什么的时间上下文。

目的不是做日程系统，而是防止“他刚说去玩，下一句就问玩完了吗”。
按对话把最近一次明确的外出/活动记下来，带预计结束时间；过期后只作为
“可能结束了”的提醒，仍然不直接追问完成度。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

# (正则, 活动名, 预计分钟)
ACTIVITY_RULES: tuple[tuple[re.Pattern[str], str, int], ...] = (
    (re.compile(r"(去|出去|出门).{0,4}(玩|逛|转转)"), "玩", 120),
    (re.compile(r"(打游戏|开黑|玩游戏)"), "打游戏", 120),
    (re.compile(r"(去)?(吃饭|吃午饭|吃晚饭|吃个饭)"), "吃饭", 45),
    (re.compile(r"(去)?(洗澡|洗个澡)"), "洗澡", 30),
    (re.compile(r"(去)?(睡觉|睡了|午睡|休息一下)"), "睡觉", 480),
    (re.compile(r"(去)?(上班|工作|加班)"), "上班", 180),
    (re.compile(r"(去)?(上课|学校|自习)"), "上课", 120),
    (re.compile(r"(去)?(练琴|练吉他|排练)"), "练琴", 60),
    (re.compile(r"(去)?(运动|跑步|健身|散步)"), "运动", 60),
    (re.compile(r"(去)?(看电影|看剧|追剧|看书)"), "看东西", 120),
    (re.compile(r"(去)?(逛街|购物)"), "逛街", 120),
    (re.compile(r"(去)?(旅行|旅游|出门)"), "出门", 240),
)

RETURN_WORDS = (
    "回来了", "回来了", "玩完了", "吃完了", "洗完", "睡醒", "下班", "下课",
    "结束了", "到家了", "我回来了", "刚回来", "回来了。", "不玩了",
)


@dataclass(frozen=True)
class UserActivity:
    activity: str
    started_at: str
    expected_until: str
    source_text: str = ""

    def age_minutes(self, now: datetime) -> float:
        try:
            start = datetime.fromisoformat(self.started_at)
            return max(0.0, (now - start).total_seconds() / 60)
        except (TypeError, ValueError):
            return 0.0

    def is_overdue(self, now: datetime) -> bool:
        try:
            return now >= datetime.fromisoformat(self.expected_until)
        except (TypeError, ValueError):
            return False


def detect_activity(text: str) -> tuple[str, int] | None:
    body = str(text or "").strip()
    if not body or len(body) > 120:
        return None
    for pattern, label, minutes in ACTIVITY_RULES:
        if pattern.search(body):
            return label, minutes
    return None


def _mentions_return(text: str) -> bool:
    body = str(text or "")
    return any(word in body for word in RETURN_WORDS)


def record_user_activity(
    db: Any,
    world_id: str,
    conversation_id: str,
    text: str,
    *,
    now: datetime | None = None,
) -> None:
    """从用户话里记录/清除当前活动；失败不应影响回复。"""
    if not conversation_id:
        return
    moment = now or datetime.now().astimezone()
    if _mentions_return(text):
        db.execute(
            "DELETE FROM user_activity WHERE world_id = ? AND conversation_id = ?",
            (world_id, conversation_id),
        )
        return
    found = detect_activity(text)
    if found is None:
        return
    label, minutes = found
    until = moment + timedelta(minutes=max(5, minutes))
    db.execute(
        "INSERT INTO user_activity"
        "(world_id, conversation_id, activity, started_at, expected_until, source_text, updated_at)"
        " VALUES(?,?,?,?,?,?,?)"
        " ON CONFLICT(world_id, conversation_id) DO UPDATE SET"
        " activity=excluded.activity, started_at=excluded.started_at,"
        " expected_until=excluded.expected_until, source_text=excluded.source_text,"
        " updated_at=excluded.updated_at",
        (
            world_id,
            conversation_id,
            label,
            moment.isoformat(timespec="seconds"),
            until.isoformat(timespec="seconds"),
            str(text or "")[:160],
            moment.isoformat(timespec="seconds"),
        ),
    )


def current_activity(
    db: Any,
    world_id: str,
    conversation_id: str,
    *,
    now: datetime | None = None,
    stale_after_minutes: int = 360,
) -> UserActivity | None:
    if not conversation_id:
        return None
    row = db.query_one(
        "SELECT activity, started_at, expected_until, source_text FROM user_activity"
        " WHERE world_id = ? AND conversation_id = ?",
        (world_id, conversation_id),
    )
    if row is None:
        return None
    activity = UserActivity(
        activity=str(row["activity"]),
        started_at=str(row["started_at"]),
        expected_until=str(row["expected_until"]),
        source_text=str(row["source_text"] or ""),
    )
    moment = now or datetime.now().astimezone()
    if activity.age_minutes(moment) > max(60, stale_after_minutes):
        return None
    return activity


def activity_prompt_line(activity: UserActivity | None, *, now: datetime | None = None) -> str:
    if activity is None:
        return ""
    moment = now or datetime.now().astimezone()
    age = int(activity.age_minutes(moment))
    if activity.is_overdue(moment):
        return (
            f"【时间连续性】他大约 {age} 分钟前说要去{activity.activity}，预计时间已经过了。"
            "不要直接追问“玩完了吗/结束了吗/怎么还没好”；先等他说，或只自然地问一句是否还顺利。"
        )
    return (
        f"【时间连续性】他大约 {age} 分钟前说要去{activity.activity}，现在还在预计时间内。"
        "不要马上问“玩完了吗/结束了吗/做完了吗”；除非他主动说回来了。"
    )
