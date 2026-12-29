"""运行监测：跟着 bot 启停累计"有效运行时长"，按天记功能使用量。

为什么要记 session：用户不会一直开机，按自然日算会严重低估；
按"进程真正在跑的时间"累计到 24 小时，再出分析报告才有意义。
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from app.core.logging import get_logger
from app.life.reminder_delivery import PENDING
from app.life.time import local_time
from app.memory.db import Database

log = get_logger("monitor")

TARGET_HOURS = 24


# ------------------------------------------------------------------ 会话


def _last_activity(db: Database, after: datetime | None = None) -> datetime | None:
    row = db.query_one("SELECT MAX(iso) AS last FROM messages")
    if row is None or not row["last"]:
        return None
    try:
        stamp = local_time(datetime.fromisoformat(str(row["last"])))
    except ValueError:
        return None
    if after is not None and stamp < after:
        return None
    return stamp


def close_open_sessions(db: Database, *, now: datetime | None = None) -> int:
    """进程上次被直接关掉时，session 会留着；启动时按最后活动时间补上结束。"""
    moment = local_time(now)
    rows = db.query("SELECT id, started_at FROM bot_sessions WHERE ended_at = ''")
    closed = 0
    for row in rows:
        try:
            started = local_time(datetime.fromisoformat(str(row["started_at"])))
        except ValueError:
            continue
        raw = db.get_meta(f"monitor:heartbeat:{row['id']}")
        checkpoint = local_time(datetime.fromisoformat(raw)) if raw else None
        last = checkpoint or _last_activity(db, after=started) or started
        last = max(started, min(last, moment))
        seconds = max(0, int((last - started).total_seconds()))
        db.execute(
            "UPDATE bot_sessions SET ended_at = ?, seconds = ? WHERE id = ?",
            (last.isoformat(timespec="seconds"), seconds, int(row["id"])),
        )
        closed += 1
    return closed


def start_session(db: Database, *, now: datetime | None = None) -> int:
    moment = local_time(now)
    close_open_sessions(db, now=moment)
    cursor = db.execute(
        "INSERT INTO bot_sessions(started_at) VALUES(?)",
        (moment.isoformat(timespec="seconds"),),
    )
    session = int(cursor.lastrowid or 0)
    heartbeat(db, session, now=moment)
    return session


def heartbeat(db: Database, session_id: int, *, now: datetime | None = None) -> None:
    if session_id:
        db.set_meta(f"monitor:heartbeat:{session_id}", local_time(now).isoformat(timespec="seconds"))


def end_session(db: Database, session_id: int, *, now: datetime | None = None) -> None:
    if not session_id:
        return
    moment = local_time(now)
    row = db.query_one("SELECT started_at FROM bot_sessions WHERE id = ?", (session_id,))
    if row is None:
        return
    try:
        started = local_time(datetime.fromisoformat(str(row["started_at"])))
    except ValueError:
        return
    seconds = max(0, int((moment - started).total_seconds()))
    db.execute(
        "UPDATE bot_sessions SET ended_at = ?, seconds = ? WHERE id = ?",
        (moment.isoformat(timespec="seconds"), seconds, session_id),
    )


def active_hours(db: Database, *, now: datetime | None = None) -> float:
    """已完成 session + 当前正在跑的这段。"""
    total = int(db.scalar("SELECT COALESCE(SUM(seconds), 0) FROM bot_sessions", default=0) or 0)
    open_row = db.query_one("SELECT started_at FROM bot_sessions WHERE ended_at = '' ORDER BY id DESC LIMIT 1")
    if open_row is not None:
        try:
            started = local_time(datetime.fromisoformat(str(open_row["started_at"])))
            total += max(0, int((local_time(now) - started).total_seconds()))
        except ValueError:
            pass
    return total / 3600


def session_count(db: Database) -> int:
    return int(db.scalar("SELECT COUNT(*) FROM bot_sessions", default=0) or 0)


# ------------------------------------------------------------------ 计数


def bump(db: Database, feature: str, n: int = 1, *, day: str = "") -> None:
    stamp = day or datetime.now().date().isoformat()
    db.execute(
        "INSERT INTO feature_daily(day, feature, count) VALUES(?,?,?)"
        " ON CONFLICT(day, feature) DO UPDATE SET count = count + excluded.count",
        (stamp, feature, int(n)),
    )


# ------------------------------------------------------------------ 汇总


def _count(db: Database, sql: str, params: tuple[Any, ...] = ()) -> int:
    return int(db.scalar(sql, params, default=0) or 0)


def summary(db: Database, *, now: datetime | None = None) -> dict[str, Any]:
    moment = local_time(now)
    hours = active_hours(db, now=moment)
    return {
        "activeHours": round(hours, 2),
        "targetHours": TARGET_HOURS,
        "remainingHours": round(max(0.0, TARGET_HOURS - hours), 2),
        "sessions": session_count(db),
        "messages": _count(db, "SELECT COUNT(*) FROM messages"),
        "episodes": _count(db, "SELECT COUNT(*) FROM episodes"),
        "proactiveSent": _count(db, "SELECT COUNT(*) FROM messages WHERE role='assistant' AND is_proactive=1"),
        "resurfaces": _count(db, "SELECT COUNT(*) FROM resurface_log"),
        "plans": _count(db, "SELECT COUNT(*) FROM plans WHERE status = 'active'"),
        "reminders": _count(db, f"SELECT COUNT(*) FROM reminders r WHERE {PENDING}"),
        "features": {
            str(row["feature"]): int(row["count"])
            for row in db.query(
                "SELECT feature, SUM(count) AS count FROM feature_daily GROUP BY feature"
            )
        },
    }


def build_report(db: Database, *, now: datetime | None = None) -> str:
    moment = local_time(now)
    data = summary(db, now=moment)
    lines = [
        "# 运行监测报告",
        "",
        f"生成时间：{moment.isoformat(timespec='seconds')}",
        "",
        "## 有效运行",
        "",
        f"- 累计：**{data['activeHours']:.1f} 小时** / 目标 {TARGET_HOURS} 小时",
        f"- 还差：{data['remainingHours']:.1f} 小时" if data["remainingHours"] else "- 已达到分析门槛",
        f"- 启动次数：{data['sessions']}",
        "",
        "## 对话与记忆",
        "",
        f"- 消息：{data['messages']} 条",
        f"- 记忆包：{data['episodes']} 个",
        f"- 回访：{data['resurfaces']} 次",
        f"- 进行中的计划：{data['plans']}；待发提醒：{data['reminders']}",
        "",
        "## 主动消息",
        "",
        f"- 发出：{data['proactiveSent']} 条",
    ]
    rows = db.query(
        "SELECT decision, COUNT(*) AS n FROM proactive_log GROUP BY decision ORDER BY n DESC"
    )
    for row in rows:
        lines.append(f"- {row['decision']}：{row['n']}")
    lines += ["", "## 功能使用", ""]
    if data["features"]:
        for feature, count in sorted(data["features"].items(), key=lambda item: -item[1]):
            lines.append(f"- {feature}：{count}")
    else:
        lines.append("- 还没有记录到功能调用")
    lines += ["", "## 检索", ""]
    bench = db.query_one(
        "SELECT COUNT(*) AS n, AVG(recall_ms) AS recall, AVG(packets_injected) AS packets,"
        " AVG(prompt_tokens) AS prompt, AVG(completion_tokens) AS completion FROM benchmark_logs"
    )
    if bench and bench["n"]:
        lines.append(
            f"- {bench['n']} 轮；平均检索 {float(bench['recall'] or 0):.0f}ms，"
            f"注入 {float(bench['packets'] or 0):.1f} 包；"
            f"tokens {float(bench['prompt'] or 0):.0f}+{float(bench['completion'] or 0):.0f}"
        )
    else:
        lines.append("- 还没有检索记录")
    lines += ["", "## 生活", ""]
    life = db.query(
        "SELECT kind, COUNT(*) AS n FROM life_events GROUP BY kind ORDER BY n DESC"
    )
    for row in life:
        lines.append(f"- {row['kind']}：{row['n']}")
    if not life:
        lines.append("- 还没有生活事件")
    lines.append("")
    return "\n".join(lines)


def daily_series(db: Database, days: int = 7, *, now: datetime | None = None) -> list[dict[str, Any]]:
    moment = local_time(now)
    out: list[dict[str, Any]] = []
    for offset in range(days - 1, -1, -1):
        day = (moment - timedelta(days=offset)).date().isoformat()
        messages = _count(
            db, "SELECT COUNT(*) FROM messages WHERE substr(iso, 1, 10) = ?", (day,)
        )
        out.append({"day": day, "messages": messages})
    return out
