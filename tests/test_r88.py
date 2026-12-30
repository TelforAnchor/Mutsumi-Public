"""Simulated wall time, real private lane and day overlays, no delivery channel."""
import json
from datetime import timedelta

import pytest
from test_appointments import change
from test_phase3_director_autonomy import at, response, rig  # noqa: F401

from app.admin import desk_api
from app.companion import autonomy
from app.life import appointments as ap, interests

# ruff: noqa: F811


def free(rig):
    rig.settings.event_autonomy_enabled = True
    rig.settings.autonomy_continuity = False
    rig.settings.schedule_reading_enabled = False
    rig.settings.autonomy_album_enabled = False
    rig.settings.moments_enabled = False
    rig.time.now = now = at(18, 10)
    day = now.date().isoformat()
    plan = dict(date=day, template_id="school_free", phases=[
        dict(phase_id="evening", start="17:30", end="22:30", event="自由活动", location="家中", is_free=True),
        dict(phase_id="night", start="22:30", end="24:00", event="睡前休息", location="家中", is_free=True)])
    rig.memory.db.execute("INSERT OR REPLACE INTO life_day_plans VALUES('default',?,'school_free',1,?,'','')",
                          (day, json.dumps(plan)))
    return now


def last(rig):
    return json.loads(rig.memory.db.get_meta("private-life:" + rig.memory.world_id) or "{}")


def shift(**extra):
    return response(action="shift", activity="试画水彩树影", minutes=20, reason="想试试留白", **extra)


def payload(rig):
    return json.loads(rig.models.chat.await_args.args[1][-1]["content"])


async def check(rig):
    return await autonomy.check(rig, lane="private")


async def test_private_slot_is_not_its_own_stimulus(rig):
    free(rig)
    rig.models.chat.return_value = shift()
    assert await check(rig) == "shift"
    assert last(rig)["status"] == "completed", last(rig)
    assert desk_api.overview(rig)["privateSlot"]["state"] == "安排中"
    for m in (11, 20, 30, 31, 49):
        rig.time.now = at(18, m)
        assert "等待" in await check(rig)
    assert rig.models.chat.await_count == 1
    assert not rig.memory.db.scalar("SELECT COUNT(*) FROM messages")
    assert not rig.memory.db.scalar("SELECT COUNT(*) FROM life_events WHERE kind IN ('personal_goal','personal_moment','practice_finished')")


async def test_own_choice_then_return_without_assuming_progress(rig):
    now = free(rig)
    assert interests.apply(rig.memory, now, dict(op="start", title="水彩树影", next="试留白"), manual=True)
    initial = interests.snapshot(rig.memory)[0]
    rig.models.chat.side_effect = [
        shift(goal_revision=initial["revision"], next_minutes=5),
        response(action="pass", next_minutes=1, reason="先休息")]
    assert await check(rig) == "shift"
    assert last(rig)["return_at"] == at(18,30).timestamp()
    rig.time.now += timedelta(minutes=5)
    assert "等待" in await check(rig)
    rig.time.now = at(18,30)
    assert await check(rig) == "pass"
    assert payload(rig)["attention"]["私人安排"]["state"] == "时段已过"
    assert not last(rig)["return_at"] and last(rig)["checks"][-1]["revisit"]
    assert interests.snapshot(rig.memory)[0] == initial
    rig.time.now += timedelta(minutes=2)
    assert "等待" in await check(rig)


async def test_new_goal_can_start_now_then_be_dropped(rig):
    free(rig)
    rig.models.chat.return_value = response(action="interest", next_minutes=4,
        goal=dict(op="start",title="水彩树影",next="试着留白",why="对边缘的深浅有些在意"))
    assert await check(rig) == "interest"
    goal = interests.snapshot(rig.memory)[0]
    rig.time.now = at(18,14)
    rig.models.chat.return_value = response(action="interest",goal=dict(op="stopped", revision=goal["revision"]))
    assert await check(rig) == "interest"
    assert interests.snapshot(rig.memory)[0]["state"] == "closed"
    assert not interests.brief(rig.memory)
    assert not last(rig)["return_at"]


@pytest.mark.parametrize("change_in_flight", ["message","pause","switch"])
async def test_no_stale_shift(rig, change_in_flight):
    now = free(rig)
    assert interests.apply(rig.memory, now, dict(op="start", title="水彩树影", next="试留白"), manual=True)
    rev = interests.snapshot(rig.memory)[0]["revision"]

    async def race(*args, **kwargs):
        if change_in_flight == "message":
            rig.memory.store.add_message("test","user","有事找你")
        elif change_in_flight == "pause":
            interests.apply(rig.memory, now, dict(op="pause", revision=rev), manual=True)
        else:
            rig.settings.autonomy_activity_enabled = False
        return shift(goal_revision=rev)

    rig.models.chat.side_effect = race
    assert await check(rig) == "时机已变更"
    assert not last(rig).get("lease_until")
    assert not rig.memory.db.scalar("SELECT COUNT(*) FROM life_adjustments")


async def test_no_shift_option_when_disabled(rig):
    free(rig)
    rig.settings.autonomy_activity_enabled = False
    rig.models.chat.return_value = shift()
    await check(rig)
    assert "shift" not in payload(rig)["options"]
    assert not rig.memory.db.scalar("SELECT COUNT(*) FROM life_adjustments")


async def test_future_booking_preserves_free_window_and_does_not_create_result(rig):
    now = free(rig)
    change(rig.memory, ap.Proposal(op="book", day=now.date().isoformat(), slots=[
        ap.Slot(start="18:22", end="19:00", activity="一起看演出", location="家中", busy=True)
    ]), 42, now, "好，一起看演出。")
    rig.models.chat.side_effect = [shift(next_minutes=10), response(action="pass")]
    await autonomy.cycle(rig)
    assert last(rig)["action"] == "shift"
    assert desk_api.overview(rig)["privateSlot"]["end"] == "18:22"
    rig.time.now = at(18,25)
    await autonomy.cycle(rig)
    assert "演出" in rig.memory.role_snapshot().character.activity
    assert rig.models.chat.await_count == 1
    rig.time.now = at(19)
    await autonomy.cycle(rig)
    assert payload(rig)["attention"]["私人安排"]["state"] == "时段已过"
    assert rig.models.chat.await_count == 2
    assert len(ap.active(rig.memory.db, now)) == 1
    assert not rig.memory.db.scalar("SELECT COUNT(*) FROM messages")


async def test_confirmed_interruption_reopens_a_choice_and_never_replays_it(rig):
    free(rig)
    rig.models.chat.side_effect = [shift(), response(action="pass", reason="现在想休息")]
    await check(rig)
    now = rig.time.now = at(18,14)
    change(rig.memory, ap.Proposal(op="book", day=now.date().isoformat(), slots=[
        ap.Slot(start="18:15", end="18:22", activity="一起收拾桌子", location="家中")
    ]), 43, now, "好，我们一起收拾桌子。")
    rig.time.now = at(18,16)
    await autonomy.cycle(rig)
    assert "桌子" in rig.memory.role_snapshot().character.activity
    assert rig.models.chat.await_count == 1
    rig.time.now = at(18,22)
    assert "水彩" not in rig.memory.role_snapshot().character.activity
    await autonomy.cycle(rig)
    assert payload(rig)["attention"]["私人安排"]["state"] == "被打断"
    assert last(rig)["checks"][-1]["previous"]["end"] == "18:15"
    assert not desk_api.overview(rig)["privateSlot"]
    await autonomy.cycle(rig)
    assert rig.models.chat.await_count == 2


async def test_change_mind_before_interruption_restores_plan(rig):
    free(rig)
    rig.models.chat.return_value = shift()
    await check(rig)
    now = at(18,12)
    change(rig.memory, ap.Proposal(op="book", day=now.date().isoformat(), slots=[
        ap.Slot(start="18:20", end="18:40", activity="一起听唱片", location="家中")
    ]), 47, now, "好，听唱片。")
    assert desk_api.overview(rig)["privateSlot"]["end"] == "18:20"
    change(rig.memory, ap.Proposal(op="cancel", replace="47"), 50, at(18,13), "取消刚才的约定")
    assert desk_api.overview(rig)["privateSlot"]["end"] == "18:30"
    assert "水彩" in rig.memory.role_snapshot(at(18,23)).character.activity
