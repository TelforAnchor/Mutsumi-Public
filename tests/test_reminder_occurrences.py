"""临时库中的提醒投递、时区与草稿回归。只使用模拟发送器。"""
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.admin import desk_api
from app.admin.api import get_context
from app.companion import affairs, delivery, desk, expression
from app.config import Settings
from app.life import reminder_delivery
from app.life.plan_lifecycle import reminder_is_pending
from app.life.plans import add_reminder, due_reminders, pending_reminders
from app.services import build

DAY = datetime(2026, 12, 28, 11, tzinfo=ZoneInfo("Asia/Shanghai"))


@pytest.mark.parametrize("host", ["UTC", "Asia/Shanghai"])
@pytest.mark.parametrize("zone", ["Asia/Shanghai", "Europe/Paris"])
def test_reminder_wall_clock_and_deduplication(db, host, zone):
    class HostClock(datetime):
        def astimezone(self, tz=None):
            return super().astimezone(tz or ZoneInfo(host))

    local = HostClock(2026, 12, 28, 18, tzinfo=ZoneInfo(zone))
    instant = local.astimezone(UTC)
    rid = add_reminder(db, "w", "private:1", instant, "开会", timezone=zone)
    assert db.scalar("SELECT at FROM reminders WHERE id=?", (rid,)) == "2026-12-28T18:00:00"
    assert add_reminder(db, "w", "private:1", local, "开会", timezone=zone) == rid
    assert not due_reminders(db, now=instant - timedelta(seconds=1), timezone=zone)
    assert [r.id for r in due_reminders(db, now=instant, timezone=zone)] == [rid]


def test_reschedule_link_keeps_lead_and_zone_across_dst(db):
    zone = "Europe/Paris"
    stack = SimpleNamespace(db=db, world_id="w", settings=SimpleNamespace(timezone=zone))
    now = datetime(2026, 3, 27, 10, tzinfo=ZoneInfo(zone))
    at = now + timedelta(hours=3)
    todo = desk.apply(stack, "friend", desk.Entry(action="add", title="答辩", at=at.isoformat()), now, manual=True)
    alarm = desk.apply(stack, "friend", desk.Entry(action="add", title="答辩", kind="reminder",
                       at=(at - timedelta(hours=1)).isoformat()), now, manual=True)
    affairs.link(stack, todo["id"], 1, "reminder", alarm["reminder"], 1, False, now)
    later = at + timedelta(days=3)
    desk.apply(stack, "friend", desk.Entry(action="edit", id=todo["id"], revision=2, title="答辩",
               at=later.astimezone(UTC).isoformat()), now, manual=True)
    new = next(row for row in desk.entries(stack) if row["kind"] == "reminder")
    assert new["at"] == (later - timedelta(hours=1)).isoformat()
    assert not reminder_is_pending(db, alarm["reminder"])
    assert pending_reminders(db)[0].at == "2026-03-30T12:00:00"


def test_distinct_instants_in_repeated_hour_and_legacy_rows(db):
    zone = "Europe/Paris"
    first = datetime.fromisoformat("2026-10-25T02:15:00+02:00")
    second = datetime.fromisoformat("2026-10-25T02:15:00+01:00")
    a = add_reminder(db, "w", "friend", first, "喝水", timezone=zone)
    b = add_reminder(db, "w", "friend", second, "喝水", timezone=zone)
    assert a != b
    assert [r.id for r in due_reminders(db, now=first, timezone=zone)] == [a]
    assert {r.id for r in due_reminders(db, now=second, timezone=zone)} == {a, b}
    # A timezone change must not move a previously scheduled instant.
    assert [r.id for r in due_reminders(db, now=first, timezone="UTC")] == [a]
    old = db.execute("INSERT INTO reminders(world_id,conversation_id,at,text,created_at)"
                     " VALUES('legacy','friend','2026-12-28T18:00:00','交稿','2026-12-28T11:00:00')").lastrowid
    when = datetime.fromisoformat("2026-12-28T10:00:00Z")
    assert add_reminder(db, "legacy", "friend", when, "交稿") == old
    assert [r.id for r in due_reminders(db, now=when, owner=("legacy", "friend"))] == [old]
    assert db.scalar("SELECT at FROM reminders WHERE id=?", (old,)) == "2026-12-28T18:00:00"


def client_for(ctx):
    app = FastAPI()
    app.include_router(desk_api.router)
    app.dependency_overrides[get_context] = lambda: ctx
    return TestClient(app)


def test_series_keeps_clock_zone_and_coalesces_equivalent_offsets(db):
    zone = "Europe/Paris"
    stack = SimpleNamespace(db=db, world_id="w", settings=SimpleNamespace(timezone=zone))
    now = datetime(2026, 3, 28, 9, tzinfo=ZoneInfo(zone))
    at = now + timedelta(hours=1)
    event = desk.Entry(action="add", title="喝水", kind="reminder", repeat="daily", at=at.isoformat())
    row = desk.apply(stack, "friend", event, now, manual=True)
    desk.apply(stack, "friend", event.model_copy(update={"at": at.astimezone(UTC).isoformat()}), now, manual=True)
    assert len(desk.entries(stack)) == 1
    reminder_delivery.record_uncertain(db, row["reminder"], at, "unknown", [])
    stack.settings.timezone = "Asia/Shanghai"
    desk.reconcile(stack, "friend", at.astimezone(ZoneInfo(stack.settings.timezone)))
    assert desk.entries(stack)[0]["at"] == "2026-03-29T10:00:00+02:00"
    assert pending_reminders(db)[0].at == "2026-03-29T16:00:00"


def test_repeating_draft_cannot_be_completed_or_implicitly_activated(db):
    stack = SimpleNamespace(db=db, world_id="w")
    ctx = SimpleNamespace(memory=stack, clock=SimpleNamespace(now=lambda: DAY), settings=SimpleNamespace(admin_token=""),
                          access=SimpleNamespace(owner=lambda: SimpleNamespace(key="friend")))
    with client_for(ctx) as client:
        form = dict(title="打卡", kind="todo", repeat="daily", at=(DAY + timedelta(days=1)).isoformat())
        draft = client.post("/api/desk", json={"action": "draft", **form}).json()
        ref = {"id": draft["id"], "revision": 1}
        assert client.post("/api/desk", json={"action": "done", **ref}).status_code == 422
        assert desk.entries(stack) == [draft]
        active = client.post("/api/desk", json={"action": "activate", **ref, **form}).json()
        ref["revision"] = active["revision"]
        assert client.post("/api/desk", json={"action": "activate", **ref, **form}).status_code == 422
        result = client.post("/api/desk", json={"action": "done", **ref}).json()
        assert result["status"] == "active" and result["at"] == (DAY + timedelta(days=2)).isoformat()


@pytest.mark.parametrize("outcome", ["partial", "unknown"])
async def test_daily_uncertain_delivery_does_not_retry_or_block_future_days(tmp_path, monkeypatch, outcome):
    ctx = build(Settings(_env_file=None, data_dir=tmp_path, allowed_users=[1], log_level="WARNING"))
    now = DAY
    ctx.clock.now = lambda: now
    ctx.sender = SimpleNamespace(send_text=AsyncMock())
    db = ctx.memory.db
    fake = AsyncMock(return_value=SimpleNamespace(status=outcome, delivered=["已到达的部分"]))
    monkeypatch.setattr(delivery, "send", fake)
    monkeypatch.setattr(expression, "express", AsyncMock(return_value=SimpleNamespace(
        is_pass=False, state_update={}, outgoing_bubbles=lambda: ["准备提醒"])))
    try:
        start = DAY + timedelta(minutes=1)
        row = desk.apply(ctx.memory, "private:1", desk.Entry(action="add", title="喝水", repeat="daily",
                         kind="reminder", at=start.isoformat()), DAY, manual=True)
        ids = []
        for day in range(3):
            now = start + timedelta(days=day, minutes=1)
            ids.append(desk.entries(ctx.memory)[0]["reminder"])
            await ctx._job_reminders()
            db.close()
            db.reopen()
            await ctx._job_reminders()
            assert fake.await_count == day + 1
            assert not reminder_is_pending(db, ids[-1])
            assert not due_reminders(db, now=now)
            assert len(pending_reminders(db)) == 1
        assert len(set(ids)) == 3
        with client_for(ctx) as client:
            checks = client.get("/api/desk").json()["deliveryChecks"]
            assert {c["id"] for c in checks} == set(ids)
            assert all(c["status"] == outcome and c["delivered"] == ["已到达的部分"] for c in checks)
            for _ in range(2):
                assert client.post(f"/api/desk/deliveries/{ids[0]}/ack").status_code == 200
            assert len(client.get("/api/desk").json()["deliveryChecks"]) == 2
            current = desk.entries(ctx.memory)[0]
            assert client.post(f"/api/desk/deliveries/{current['reminder']}/ack").status_code == 404
            assert client.post("/api/desk", json=dict(action="cancel", id=row["id"],
                               revision=current["revision"])).status_code == 200
        now += timedelta(days=2)
        await ctx._job_reminders()
        assert fake.await_count == 3
        assert db.scalar("SELECT COUNT(*) FROM messages") == 0
    finally:
        await ctx.llm_client.close()
        db.close()


def test_existing_unknown_marker_does_not_skip_today_after_restart(db):
    stack = SimpleNamespace(db=db, world_id="w")
    row = desk.apply(stack, "friend", desk.Entry(action="add", title="喝水", kind="reminder",
                     repeat="daily", at=(DAY + timedelta(minutes=1)).isoformat()), DAY, manual=True)
    db.set_meta(f"reminder:unknown:{row['reminder']}", (DAY + timedelta(minutes=2)).isoformat())
    now = DAY + timedelta(days=1, minutes=2)
    desk.reconcile(stack, "friend", now)
    assert [r.at for r in due_reminders(db, now=now)] == ["2026-12-29T11:01:00"]


def test_one_off_delivery_review_is_scoped_and_idempotent(db):
    stack = SimpleNamespace(db=db, world_id="w")
    row = desk.apply(stack, "friend", desk.Entry(action="add", title="喝水", kind="reminder",
                     at=(DAY + timedelta(minutes=1)).isoformat()), DAY, manual=True)
    rid = row["reminder"]
    now = DAY + timedelta(minutes=2)
    reminder_delivery.record_uncertain(db, rid, now, "partial", ["喝水"])
    desk.reconcile(stack, "friend", now)
    assert desk.entries(stack)[0]["settlement"] == "送达未确认"
    assert not reminder_delivery.checks(db, "w", "other")
    assert not reminder_delivery.acknowledge(db, "other", "friend", rid, now)
    assert not reminder_delivery.acknowledge(db, "w", "other", rid, now)
    assert reminder_delivery.acknowledge(db, "w", "friend", rid, now)
    old = db.get_meta(f"reminder:unknown:{rid}")
    assert reminder_delivery.acknowledge(db, "w", "friend", rid, now + timedelta(days=1))
    assert old == db.get_meta(f"reminder:unknown:{rid}")
    assert not due_reminders(db, now=now)
    assert not pending_reminders(db)
    assert not db.scalar("SELECT sent FROM reminders WHERE id=?", (rid,))


def test_web_alarm_round_trip_with_android_dayclock_contract(db):
    stack = SimpleNamespace(db=db, world_id="w", settings=SimpleNamespace(timezone="Asia/Shanghai"))
    ctx = SimpleNamespace(memory=stack, clock=SimpleNamespace(now=lambda: DAY), settings=SimpleNamespace(admin_token=""),
                          access=SimpleNamespace(owner=lambda: SimpleNamespace(key="friend")))
    with client_for(ctx) as client:
        form = dict(action="add", title="打卡", kind="alarm", repeat="daily", at="2026-12-28T10:00:00Z")
        row = client.post("/api/desk", json=form).json()
        phone = client.get("/api/desk?phone=true").json()
        assert phone == {"items": [dict(id=row["id"], revision=1, kind="alarm", title="打卡",
                                        at="2026-12-28T18:00:00+08:00", repeat="daily",
                                        device="pending", check_clock=False)]}
        request = dict(id=row["id"], revision=1, state="requested")
        sent = client.post("/api/desk/device", json=request).json()
        assert sent["device"] == "requested" and sent["revision"] == 2
        request["state"] = "confirmed"
        assert client.post("/api/desk/device", json=request).status_code == 409
        request["revision"] = sent["revision"]
        assert client.post("/api/desk/device", json=request).json()["device"] == "confirmed"
