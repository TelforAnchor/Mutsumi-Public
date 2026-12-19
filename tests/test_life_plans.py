"""计划与提醒：解析、CRUD、到期、上下文。"""

from __future__ import annotations

from datetime import datetime, timedelta

from app.life.plans import (
    add_plan,
    add_reminder,
    delete_plan,
    due_checks,
    due_reminders,
    list_plans,
    mark_checked,
    mark_reminder_sent,
    parse_reminder,
    plans_context_line,
    update_plan,
)
from app.memory.db import Database


class TestParseReminder:
    def test_tomorrow_afternoon(self) -> None:
        now = datetime(2026, 10, 20, 10, 0)
        parsed = parse_reminder("明天下午三点提醒我交稿", now=now)
        assert parsed is not None
        when, text = parsed
        assert when == datetime(2026, 10, 21, 15, 0)
        assert "交稿" in text

    def test_tonight(self) -> None:
        now = datetime(2026, 10, 20, 10, 0)
        parsed = parse_reminder("今晚八点提醒我吃药", now=now)
        assert parsed is not None
        assert parsed[0] == datetime(2026, 10, 20, 20, 0)

    def test_relative_minutes(self) -> None:
        now = datetime(2026, 10, 20, 10, 0)
        parsed = parse_reminder("30分钟后提醒我关火", now=now)
        assert parsed is not None
        assert parsed[0] == now + timedelta(minutes=30)

    def test_without_time_returns_none(self) -> None:
        assert parse_reminder("记得提醒我") is None

    def test_past_time_rolls_to_tomorrow(self) -> None:
        now = datetime(2026, 10, 20, 21, 0)
        parsed = parse_reminder("今天八点提醒我", now=now)
        assert parsed is not None
        assert parsed[0].day == 21


class TestPlans:
    def test_crud(self, db: Database) -> None:
        plan_id = add_plan(db, "w1", "这周画完设计稿", steps=["找参考", "上色"])
        assert plan_id

        plans = list_plans(db, "w1")
        assert len(plans) == 1
        assert plans[0].steps == ["找参考", "上色"]

        assert update_plan(db, plan_id, title="改标题", steps=["一步"])
        assert list_plans(db, "w1")[0].title == "改标题"

        assert delete_plan(db, plan_id)
        assert list_plans(db, "w1") == []

    def test_due_and_mark(self, db: Database) -> None:
        past = datetime(2026, 10, 20, 1, 0)
        future = datetime(2026, 10, 21, 1, 0)
        add_plan(db, "w1", "早点完成", now=past - timedelta(days=2), due_at=past)
        add_plan(db, "w1", "晚点完成", now=future, due_at=future)

        due = due_checks(db, "w1", now=datetime(2026, 10, 20, 12, 0))
        assert len(due) == 1 and due[0].title == "早点完成"

        mark_checked(db, due[0], now=datetime(2026, 10, 20, 12, 0))
        assert due_checks(db, "w1", now=datetime(2026, 10, 20, 12, 0)) == []

    def test_context_line(self, db: Database) -> None:
        add_plan(db, "w1", "画完设计稿", steps=["a", "b"])
        line = plans_context_line(db, "w1")
        assert "画完设计稿" in line and "2 步" in line


class TestReminders:
    def test_due_and_sent(self, db: Database) -> None:
        at = datetime(2026, 10, 20, 15, 0)
        add_reminder(db, "w1", "private:100", at, "交稿", now=at - timedelta(hours=1))
        add_reminder(db, "w1", "private:100", at + timedelta(hours=5), "晚点", now=at)

        due = due_reminders(db, now=at)
        assert len(due) == 1 and due[0].text == "交稿"

        mark_reminder_sent(db, due[0].id)
        assert due_reminders(db, now=at) == []

    def test_pending_filter(self, db: Database) -> None:
        at = datetime(2026, 10, 20, 15, 0)
        add_reminder(db, "w1", "private:100", at, "给他", now=at)
        add_reminder(db, "w1", "private:200", at, "给别人", now=at)
        from app.life.plans import pending_reminders

        items = pending_reminders(db, "private:100")
        assert len(items) == 1 and items[0].text == "给他"


class TestReminderDirectVariants:
    def test_remind_me_with_particle(self) -> None:
        now = datetime(2026, 10, 20, 10, 0)
        parsed = parse_reminder("明天下午三点提醒一下我交稿", now=now)
        assert parsed is not None
        assert parsed[0] == datetime(2026, 10, 21, 15, 0)
        assert "交稿" in parsed[1]

    def test_call_me_variant(self) -> None:
        now = datetime(2026, 10, 20, 10, 0)
        parsed = parse_reminder("明天下午三点叫我交稿", now=now)
        assert parsed is not None
        assert parsed[0] == datetime(2026, 10, 21, 15, 0)
        assert "交稿" in parsed[1]

    def test_half_hour(self) -> None:
        now = datetime(2026, 10, 20, 10, 0)
        parsed = parse_reminder("明天下午三点半提醒我交稿", now=now)
        assert parsed is not None
        assert parsed[0].hour == 15 and parsed[0].minute == 30

    def test_duplicate_request_returns_same_id(self, db: Database) -> None:
        at = datetime(2026, 10, 20, 15, 0)
        first = add_reminder(db, "w1", "private:100", at, "交稿", now=at)
        second = add_reminder(db, "w1", "private:100", at, "交稿", now=at)
        assert first == second
        assert db.scalar("SELECT COUNT(*) FROM reminders") == 1
