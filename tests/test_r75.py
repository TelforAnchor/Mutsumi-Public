"""Contact decisions over a shared timeline, with an isolated sender."""
import json
from datetime import timedelta
from types import SimpleNamespace

import pytest
import test_contact_chain
import test_phase3_director_autonomy
from test_contact_chain import NOW, decision
from test_phase3_director_autonomy import response

from app.companion import autonomy, interaction, invitations
from app.proactive import contact

rig = test_phase3_director_autonomy.rig
contact_rig = test_contact_chain.rig

KEY = "private:1"


def test_scoped_invites(contact_rig):
    stack, *_ = contact_rig
    noon = NOW.replace(hour=12)
    evening = NOW.replace(hour=17)
    stack.clock.now = lambda: noon
    mid = stack.record_message(KEY, "assistant", "一起吃午饭吗？", meta={"delivery_status": "confirmed"})
    stack.db.execute("UPDATE messages SET epoch=? WHERE id=?", (noon.timestamp(), mid))
    assert invitations.blocked(stack, KEY, noon, "我们一起吃饭吧？")
    assert not invitations.blocked(stack, KEY, evening, "我们一起吃晚饭吗？")
    assert not invitations.blocked(stack, KEY, evening, "一起看电影吗？")
    assert not invitations.blocked(stack, KEY, noon, "明天一起吃午饭吗？")
    assert invitations.slot("吃饭", "明天一起吃晚饭吧", noon) == invitations.slot(
        "吃饭", "一起吃饭吧", evening + timedelta(days=1))


def test_life_edges_and_timed_evidence(rig):
    now = rig.time.now.replace(hour=16, minute=47)
    rig.time.now = now - timedelta(minutes=57)
    mid = rig.memory.record_message(KEY, "user", "我在改稿子。")
    rig.memory.db.execute("UPDATE messages SET epoch=? WHERE id=?", (rig.time.now.timestamp(), mid))
    rig.time.now = now
    role = SimpleNamespace(phase={"label": "休息"}, scene={"scene": "together", "proximity": "共同住所"},
                           character=SimpleNamespace(location="家", activity="休息"), availability="free",
                           plan={"phases": [{"label": "晚餐", "start": "17:00", "end": "18:00"}]})
    frame = interaction.context(rig.memory, role, KEY, now, rig.settings, {})
    assert frame["last_user_min"] == 57 and frame["edge"] == "临近晚餐"
    assert not interaction.intention(frame, {"form": "action"})
    assert interaction.intention(frame, {"form": "remark"})["expects_reply"] is False
    wish = interaction.retain(frame, {"action": "defer", "wish": "他改完再叫他"}, KEY, now)
    assert interaction.active_wish({"wish": wish}, now, True, KEY, frame["visit"])
    assert not interaction.active_wish({"wish": wish}, now + timedelta(hours=2), True, KEY, frame["visit"])
    assert not interaction.active_wish({"wish": wish}, now, True, KEY, [])
    role.phase["journey"] = True
    assert not interaction.opportunity(role, now, rig.settings)[-2]
    role.scene.update(proximity="同一房间", scene="remote")
    assert interaction.scope(role, KEY) == "线上"


async def test_soft_wish_returns_and_is_released(rig):
    rig.settings.event_autonomy_enabled = rig.settings.proactive_enabled = True
    rig._can_deliver = lambda: True
    target = SimpleNamespace(key=KEY, world_id=rig.memory.world_id)
    rig.access = SimpleNamespace(owner=lambda: target, proactive_targets=lambda: [target], proactive_quota=lambda _: 4)
    rig.models.chat.side_effect = [response(action="defer", wish="等他看完这页", next_minutes=2),
                                   response(action="pass", reason="已经说过了")]
    assert await autonomy.check(rig, lane="contact") == "defer"
    assert "等待" in await autonomy.check(rig, lane="contact")
    rig.time.now += timedelta(minutes=2)
    assert await autonomy.check(rig, lane="contact") == "pass"
    asked = json.loads(rig.models.chat.await_args.args[1][1]["content"])
    assert asked["scene"]["wish"] == "等他看完这页"
    assert not json.loads(rig.memory.db.get_meta("autonomy:" + rig.memory.world_id))["wish"]
    assert "等待" in await autonomy.check(rig, lane="contact")


@pytest.mark.parametrize("form,waiting", [("remark", 0), ("ask", 1)])
async def test_only_count_expected_answers(contact_rig, form, waiting):
    stack, models, planner, sender = contact_rig
    role = stack.role_snapshot(NOW)
    frame = interaction.context(stack, role, KEY, NOW, stack.settings, {})
    models.script = [decision()]
    result = await contact.run(planner, stack, KEY, send=True, force=True, effort="brief",
                               interaction=interaction.intention(frame, {"form": form}))
    assert result.sent and sender.sent, result.blocked_reason
    assert contact.snapshot(stack, KEY)["unanswered"] == waiting
