"""运行监测：会话累计、崩溃恢复、功能计数、报告。"""

from __future__ import annotations

from datetime import datetime, timedelta

from app import monitor
from app.memory.db import Database


def test_session_accumulates(db: Database) -> None:
    start = datetime(2026, 10, 20, 9, 0)
    session = monitor.start_session(db, now=start)
    monitor.end_session(db, session, now=start + timedelta(hours=2))

    assert monitor.active_hours(db, now=start + timedelta(hours=5)) == 2.0
    assert monitor.session_count(db) == 1


def test_crash_recovery_uses_last_activity(db: Database) -> None:
    now = datetime(2026, 10, 20, 12, 0)
    started = now - timedelta(hours=5)
    db.execute(
        "INSERT INTO bot_sessions(started_at) VALUES(?)",
        (started.isoformat(timespec="seconds"),),
    )
    db.execute(
        "INSERT INTO messages(world_id, conversation_id, role, content, iso, epoch)"
        " VALUES('w1','private:1','user','最后一句',?,?)",
        ((now - timedelta(hours=2)).isoformat(timespec="seconds"), 1.0),
    )

    monitor.start_session(db, now=now)

    row = db.query_one("SELECT ended_at, seconds FROM bot_sessions ORDER BY id LIMIT 1")
    assert row is not None
    assert row["ended_at"] == (now - timedelta(hours=2)).isoformat(timespec="seconds")
    assert row["seconds"] == 3 * 3600


def test_bump_and_summary(db: Database) -> None:
    monitor.bump(db, "resurface", 2)
    monitor.bump(db, "resurface", 1)
    monitor.bump(db, "typing_ok")

    data = monitor.summary(db, now=datetime(2026, 10, 20, 12, 0))

    assert data["features"]["resurface"] == 3
    assert data["features"]["typing_ok"] == 1
    assert data["activeHours"] == 0
    assert data["remainingHours"] == 24


def test_report_mentions_remaining_hours(db: Database) -> None:
    report = monitor.build_report(db, now=datetime(2026, 10, 20, 12, 0))

    assert "有效运行" in report
    assert "还差" in report


def test_report_reaches_target(db: Database) -> None:
    start = datetime(2026, 10, 19, 8, 0)
    session = monitor.start_session(db, now=start)
    monitor.end_session(db, session, now=start + timedelta(hours=25))

    data = monitor.summary(db, now=datetime(2026, 10, 20, 12, 0))

    assert data["activeHours"] == 25
    assert data["remainingHours"] == 0
    assert "已达到分析门槛" in monitor.build_report(db, now=datetime(2026, 10, 20, 12, 0))
