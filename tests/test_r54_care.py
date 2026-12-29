"""R54. All time advances, deliveries, users and memories here are synthetic."""
from datetime import timedelta
from types import SimpleNamespace

import pytest
import test_contact_chain
from fastapi import HTTPException
from test_contact_chain import NOW, decision
from test_r29_r30 import user
from test_r40_working_memory_and_tom import T, W, add

from app.admin.proactive_api import CareIn, change_care
from app.desktop.reactions import mood_emotion
from app.llm.director import AppraisalProposal, appraise
from app.memory import compiler
from app.proactive import contact

rig = test_contact_chain.rig

KEY = "private:1"


@pytest.mark.parametrize("text, signal", [
    ("想静静", "space"), ("我想一个人待一会", "space"), ("我先去开会了", "busy"),
    ("我在上课", "busy"), ("我先忙，晚点再聊", "busy"), ("我正在开车", "busy"),
    ("我在打游戏", ""), ("我今天压力好大，真的很难过", "low"), ("我有点委屈", "low"),
    ("（语音转写：我心情不好）", "low"), ("我有点难过，但已经好多了", "better"),
    ("我好累", ""), ("嗯", ""), ("我朋友很伤心", ""), ("我不难过了", "better"),
    ("如果我说我想静静", ""), ("她说想静静", ""), ("他问我难过吗", ""),
    ("“我想哭”是歌词", ""), ("我不想聊了", "space"), ("我忙完了", "back"),
    ("我想一个人静静，别打扰我", "space"), ("我有点难过，先别发消息", "space"),
    ("陪我聊聊", "back"), ("明天我上课", ""), ("我今天不忙了", ""),
])
def test_evidence(text, signal):
    assert contact._signal(text) == signal


@pytest.mark.parametrize("words,minutes", [("先别打扰我", 180), ("我现在开会", 90)])
async def test_busy_and_space(rig, words, minutes):
    stack, models, planner, sender = rig
    user(stack, words, NOW)
    user(stack, "嗯", NOW + timedelta(seconds=1))
    planner.clock.now = lambda: NOW + timedelta(minutes=minutes-1)
    assert not (await contact.run(planner, stack, KEY, send=True, force=True, source="window")).sent
    assert not models.calls and not sender.sent
    assert not contact.care_view(stack, KEY, {}, NOW+timedelta(minutes=minutes))["blocked"]
    user(stack, "忙完了，陪我聊聊", planner.clock.now())
    assert contact.care_view(stack, KEY, {}, planner.clock.now())["kind"] == "back"


@pytest.mark.parametrize("speak", [False, True])
async def test_one_consideration_per_disclosure(rig, speak):
    stack, models, planner, sender = rig
    user(stack, "我心情不好", NOW)
    planner.clock.now = lambda: NOW + timedelta(minutes=31)
    models.script = [decision(speak, "要出去走走吗？" if speak else "")]
    assert (await contact.run(planner, stack, KEY, send=True)).sent == speak
    assert len(sender.sent) == int(speak)
    user(stack, "嗯", NOW + timedelta(hours=1))
    contact.answered(stack, KEY, NOW+timedelta(hours=1), 0)
    assert contact.care_state(stack, KEY, contact.snapshot(stack, KEY), NOW+timedelta(hours=2)) == (False, "")
    user(stack, "我现在好想哭", NOW + timedelta(hours=2))
    assert contact.care_state(stack, KEY, {}, NOW+timedelta(hours=3))[0]


async def test_controls_reject_stale_release(rig):
    stack, _, planner, sender = rig
    ctx = SimpleNamespace(clock=planner.clock, memory=stack, access=SimpleNamespace(
        owner=lambda: SimpleNamespace(key=KEY, world_id=stack.world_id)))
    user(stack, "开会中", NOW)
    mid = contact.care_view(stack, KEY, {}, NOW)["signalId"]
    config = CareIn(policy="natural", reflect=False, resumeEvidence=mid)
    await change_care(ctx, config)
    assert contact.care_state(stack, KEY, {}, NOW) == (False, "")
    user(stack, "我想静静", NOW)
    with pytest.raises(HTTPException):
        await change_care(ctx, config)
    assert contact.care_state(stack, KEY, {}, NOW)[1]
    assert not sender.sent


async def test_private_reflection_does_not_reinforce_evidence(db):
    add(db, "论文有点烦")
    await compiler.compile_card(db, W, now=T)
    now = NOW.fromtimestamp(T, NOW.tzinfo)
    item = compiler.contact_material(db, W, now)
    before = dict(db.query_one("SELECT * FROM latent_concerns WHERE id=?", (item["id"],)))
    assert compiler.reflect(db, W, now, item, "wait")
    assert not compiler.reflect(db, W, now, item, "remember")
    assert compiler.contact_material(db, W, now) is None
    assert compiler.reflections(db, W, now)[0]["stance"] == "wait"
    assert dict(db.query_one("SELECT * FROM latent_concerns WHERE id=?", (item["id"],))) == before
    compiler.close_concern(db, W, item["id"], "resolved", T+1)
    assert not compiler.reflections(db, W, T+2)


def test_time_decay_does_not_depend_on_heartbeat_or_read_count(rig):
    stack, *_ = rig
    state = stack.state
    state.patch(mood_updated_at=NOW.isoformat(), intensity=76, tension_level=55, sub_mood="担心",
                remaining_turns=3, half_life_minutes=45, mood_reason="模拟")
    later = NOW+timedelta(minutes=46)
    once = state.at(later)
    for _ in range(3):
        assert mood_emotion(stack.role_snapshot(later).character) == "worried"
    assert state.get().tension_level == 55
    for i in range(1, 47):
        state.decay_emotion(now=NOW+timedelta(minutes=i))
    assert (once.intensity, once.tension_level) == (state.get().intensity, state.get().tension_level)
    final = state.decay_emotion(now=NOW+timedelta(minutes=90))
    assert not final.sub_mood and not final.mood_reason and not final.remaining_turns


def test_reassurance_and_single_tension_change(rig):
    stack, *_ = rig
    stack.state.patch(mood_updated_at=NOW.isoformat(), sub_mood="担心", remaining_turns=3, tension_level=50)
    assert appraise(stack, AppraisalProposal(tension_delta=-10, sub_mood="安心", intensity=.2), NOW, KEY)
    stack.apply_turn_emotion("happy", 1, fresh_mood=True, appraised_tension=True)
    assert stack.state.get().tension_level == 40
    assert mood_emotion(stack.role_snapshot(NOW).character) == "calm"
