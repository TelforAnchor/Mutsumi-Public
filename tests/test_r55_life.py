"""Synthetic timelines only. No live messages, APIs, or original archives."""
from datetime import timedelta
from types import SimpleNamespace

import pytest
import test_contact_chain
import test_phase3_director_autonomy
from fastapi import HTTPException
from test_contact_chain import NOW, decision
from test_phase3_director_autonomy import DAY, response
from test_r48_daybook import enable

from app.admin.desk_api import PaceChange, edit_pace, overview
from app.companion import autonomy, invitations
from app.life import pace
from app.proactive import contact

rig = test_phase3_director_autonomy.rig
contact_rig = test_contact_chain.rig

KEY = "private:1"


def test_same_hour_different_nights(rig):
    stack = rig.memory
    now = DAY.replace(hour=11)
    original = stack.role_snapshot(now).public()["pace"]
    assert original["basis"] == "作息估算"
    pace.correct(stack, now, now-timedelta(hours=12), now-timedelta(minutes=15))
    assert stack.role_snapshot(now).pace["energy"] == "刚醒"
    pace.correct(stack, now, now-timedelta(hours=7), now-timedelta(hours=3))
    assert stack.role_snapshot(now).pace["energy"] == "疲惫"
    pace.correct(stack, now, None, None)
    assert stack.role_snapshot(now).pace == original


def test_clock_observation_does_not_invent_sleep_on_restart(rig):
    stack = rig.memory
    pace.observe(stack, DAY, False)
    pace.observe(stack, DAY+timedelta(minutes=3), True)
    assert "observed" not in pace.observe(stack, DAY+timedelta(hours=5), False)
    now = DAY+timedelta(hours=5)
    for i in range(1, 32):
        pace.observe(stack, now+timedelta(minutes=i*5), True)
    end = now+timedelta(minutes=160)
    pace.observe(stack, end, False)
    view = pace.snapshot(stack, rig.settings, end, None, None, "free")
    assert view["sleep_minutes"] == 155 and view["basis"] == "连续运行记录"
    assert view["energy"] == "刚醒"


def test_load_counts_elapsed_only_and_rest(rig):
    plan = {"phases": [
        {"event": "上课", "start": "09:00", "end": "11:30", "is_free": False},
        {"event": "休息", "start": "11:30", "end": "12:30"},
        {"event": "排练", "start": "13:00", "end": "16:00"},
    ]}
    def read(h, m):
        return pace.snapshot(rig.memory, rig.settings, DAY.replace(hour=h, minute=m), plan, None, "free")
    assert read(10, 0)["load_minutes"] == 60
    assert read(11, 30)["energy"] == "疲惫"
    assert read(12, 30)["continuous_minutes"] == 0
    assert read(12, 30)["load_minutes"] == 30


@pytest.mark.parametrize("mode", ["journey", "adjustment", "autonomous", "interrupted"])
def test_protected_clock_and_activity(mode):
    phase = dict(phase_id="p", start="09:00", end="11:00", event="在谱纸上画一道线")
    assert "练琴" in pace.broad_activity(phase)
    role = SimpleNamespace(key="abc", pace=dict(elapsed=60, left=60), plan={}, phase=phase,
                           scene={}, availability="free")
    assert pace.checkpoint(role)
    role.phase[mode] = True
    assert not pace.checkpoint(role)


async def test_midpoint_once_without_contact(rig, monkeypatch):
    enable(rig)
    rig.models.chat.return_value = response(action="pass", reason="继续手头的事")
    monkeypatch.setattr(pace, "checkpoint", lambda role: "")
    assert await autonomy.check(rig) == "pass"
    original = rig.models.chat.await_count
    monkeypatch.setattr(pace, "checkpoint", lambda role: role.key)
    assert await autonomy.check(rig) == "pass"
    assert "等待" in await autonomy.check(rig)
    assert rig.models.chat.await_count == original + 1


def save(stack, sender, text, offset, status="confirmed"):
    mid = stack.record_message(KEY, sender, text, meta={"delivery_status": status})
    stack.db.execute("UPDATE messages SET epoch=? WHERE id=?", (NOW.timestamp()+offset, mid))
    return mid


@pytest.mark.parametrize("text", ["不要一起去吃饭", "我不想一起散步", "我们一起吃了什么？", "她说要不要一起去散步？"])
def test_non_invitation(text):
    assert not invitations.topic(text)


def test_only_real_confirmed_offers_and_ambiguity(contact_rig):
    stack, *_ = contact_rig
    save(stack, "assistant", "要不要一起吃饭？", -90, "unknown")
    assert not invitations.recent(stack, KEY, NOW)
    first = save(stack, "assistant", "要不要一起散步？", -50)
    save(stack, "assistant", "一起看电影吗？", -40)
    save(stack, "user", "好", -30)
    assert [x["status"] for x in invitations.recent(stack, KEY, NOW)] == ["待回应", "待回应"]
    assert invitations.blocked(stack, KEY, NOW, "我们一起走走吧？")
    invitations.dismiss(stack, KEY, NOW, first)
    assert len(invitations.recent(stack, KEY, NOW)) == 1
    assert not invitations.recent(stack, KEY, NOW+timedelta(days=3))
    assert not invitations.recent(stack, "other", NOW)


@pytest.mark.parametrize("answer,state", [("好呀", "口头答应"), ("今天没空", "婉拒或取消"),
                                          ("改天吧", "另议"), ("明天是星期几？", "待回应")])
def test_invitation_is_not_arrival(contact_rig, answer, state):
    stack, *_ = contact_rig
    before = stack.role_snapshot(NOW)
    save(stack, "user", "要不要一起吃饭？", -15)
    save(stack, "assistant", answer, -5)
    assert invitations.recent(stack, KEY, NOW)[0]["status"] == state
    after = stack.role_snapshot(NOW)
    assert after.scene == before.scene and after.key == before.key


async def test_proactive_invitation_is_not_repeated(contact_rig):
    stack, models, planner, sender = contact_rig
    models.script = [decision(text="要不要一起去散步？"), decision(text="陪我去公园走走吧。")]
    assert (await contact.run(planner, stack, KEY, send=True, force=True)).sent
    stack.db.execute("UPDATE messages SET epoch=?", (NOW.timestamp(),))
    assert invitations.recent(stack, KEY, NOW)
    second = await contact.run(planner, stack, KEY, send=True, force=True)
    assert not second.sent and len(sender.sent) == 1


def test_desk_preferences(rig):
    rig.access = SimpleNamespace(owner=lambda: SimpleNamespace(key=KEY))
    edit_pace(rig, PaceChange(action="invite", enabled=False))
    edit_pace(rig, PaceChange(action="review", enabled=False))
    status = overview(rig)
    assert not status["pace"]["enabled"] and not status["pace"]["inviting"]
    assert invitations.blocked(rig.memory, KEY, DAY, "陪我去散步吧？")
    with pytest.raises(HTTPException):
        edit_pace(rig, PaceChange(action="sleep", start=DAY, end=DAY+timedelta(hours=1)))
    assert "pace" not in overview(rig, phone=True)
