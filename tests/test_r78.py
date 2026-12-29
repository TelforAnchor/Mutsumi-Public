"""A shared address does not confer sight or move a student home."""
import json
from datetime import timedelta

import pytest

import test_phase2_state_chain as chain
from test_r38_dual_pass_and_timeline import CONV, setup_models
from app.companion import encounter, interaction, state

rig = chain.rig


def shared(rig):
    state.update(rig.stack, {"shared_home": True}, source="correction", now=rig.time.now)


def hear(rig, line, *, stamp=None):
    return state.user_evidence(rig.stack, rig.stack.role_snapshot(), text=line, conversation=CONV,
                               received_at=stamp, source="test")


@pytest.mark.parametrize("entry", ["together", "remote"])
@pytest.mark.parametrize("use_director", [False, True])
async def test_return_route_and_no_unearned_sight(rig, entry, use_director):
    shared(rig)
    if use_director:
        setup_models(rig, scene=dict(event="departed", presence="remote", evidence="我回家了"))
    await chain.say(rig, "我回家了", scene=entry)
    role = rig.stack.role_snapshot()
    assert state.contact_scene(role, CONV) == "together"
    assert role.scene["user_position"]["location"] == "玄关"
    assert not encounter.visible(role, CONV) and not role.scene.get("outward")
    assert interaction.scope(role, CONV) != "同室"
    assert json.loads(rig.stack.db.scalar("SELECT meta_json FROM messages ORDER BY id DESC LIMIT 1"))["scene"] == "together"
    assert len([h for h in state.snapshot(rig.stack)["history"] if h["source"] == "inbox:1"]) == 1


def test_home_then_near_and_stale(rig):
    shared(rig)
    assert hear(rig, "我到家了")["presence"] == "together"
    rig.time.now += timedelta(seconds=20)
    encounter.move(rig.stack, rig.stack.role_snapshot(), CONV, "near", "near")
    assert not hear(rig, "我回家了", stamp=rig.time.now - timedelta(seconds=10))
    assert encounter.visible(rig.stack.role_snapshot(), CONV)
    assert hear(rig, "我回宿舍了")["presence"] == "remote"


@pytest.mark.parametrize("line", ["我明天回家了", "我回家了吗", "如果我回家了", "我回家了，开玩笑", "他说我回家了", "我还没回家"])
def test_hypothetical(rig, line):
    shared(rig)
    assert not hear(rig, line)


def test_absent_sleep_lock_and_separate(rig):
    assert hear(rig, "我回家了")["presence"] == "remote"
    shared(rig)
    rig.time.now = chain.at(8, 2, 0)
    assert hear(rig, "我回家了")["presence"] == "together"
    assert rig.stack.role_snapshot().availability == "sleeping"
    rig.time.now = chain.at(8, 9, 15)
    assert hear(rig, "我回家了")["presence"] == "remote"
    assert "教室" in rig.stack.role_snapshot().character.location
    state.update(rig.stack, dict(web_override=dict(scene="remote", locked=True, permanent=True)),
                 source="web", now=rig.time.now)
    assert not hear(rig, "我到家了")



async def test_midnight_inbox_updates_without_waking(rig):
    shared(rig)
    rig.time.now = chain.at(8, 1, 10)
    await chain.say(rig, "我刚到家了")
    role = rig.stack.role_snapshot()
    assert role.availability == "sleeping"
    assert role.scene["user_position"]["location"] == "玄关"
    assert not encounter.visible(role, CONV)
    assert not rig.models.chat.await_count


async def test_action_replay_and_a_newer_departure(rig):
    shared(rig)
    now = rig.time.now
    for _ in range(2):
        await encounter.receive(None, rig.stack, CONV, "action", "（我回家了）", "inbox:45")
    assert sum(h["source"] == "inbox:45" for h in state.snapshot(rig.stack)["history"]) == 1
    rig.time.now += timedelta(seconds=3)
    encounter.move(rig.stack, rig.stack.role_snapshot(), CONV, "leave", "phone")
    assert not hear(rig, "我回家了", stamp=now)
    assert state.contact_scene(rig.stack.role_snapshot(), CONV) == "remote"


async def test_room_transition_same_round(rig):
    shared(rig)
    hear(rig, "我回家了")
    setup_models(rig, scene=dict(event="none", evidence="我们到了厨房"))
    await chain.say(rig, "我们到了厨房", message_id=42)
    assert rig.stack.role_snapshot().character.location == "厨房"
    assert sum(h["source"] == "inbox:42" for h in state.snapshot(rig.stack)["history"]) == 1


def test_joint_return_needs_co_presence_and_current_snapshot(rig):
    shared(rig)
    assert not hear(rig, "我们一起回家了")
    old = rig.stack.role_snapshot()
    hear(rig, "我回家了")
    assert not state.user_evidence(rig.stack, old, text="我到家了", conversation=CONV, source="other")
    assert hear(rig, "我们一起回家了")["co_location"] == "玄关"
    assert encounter.visible(rig.stack.role_snapshot(), CONV)
