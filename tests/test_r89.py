"""R89 — conditional practice decisions, isolated from interpersonal habits."""
import json
from datetime import timedelta

import pytest
from fastapi import HTTPException

from app.admin.life_api import InterestChange, edit_interest
from app.companion import learning
from app.life import interest_views as views, interests
from test_phase3_director_autonomy import add_event, at, response, rig

TITLE = "水彩树影"
METHOD = "画水彩树影时，等纸面微湿再叠色"
FIRST = "纸面微湿时叠色，树影柔和，细枝还看得清。"
SECOND = "这次水痕快干才画，树荫边缘很自然，枝叶没有糊。"
FAIL = "换成吸水很慢的纸，同样微湿就叠色，树枝全洇成一片。"
TRIAL = dict(op="try", quote="树影柔和", when="在棉纸上画树影", choice="微湿时再叠色")


def start(rig):
    assert interests.apply(rig.memory, at(9), dict(op="start", title=TITLE, why="想画出柔和的边缘"))


def latest(rig):
    return interests.snapshot(rig.memory)[0]


def attempt(rig, hour=10, result=FIRST, outcome="progress", minutes=20, scope="role_simulation"):
    now = at(hour)
    note = METHOD + "。" + result
    eid = add_event(rig, "practice_finished", note, now, action=METHOD,
                    outcome=outcome, phase_result=result, result_scope=scope,
                    started_at=(now - timedelta(minutes=minutes)).isoformat())
    assert interests.link_practice(rig.memory, now, eid, note, outcome, "")
    return eid


async def test_practice_flow_and_web_undo(rig):
    s = rig.memory
    start(rig)
    end = at(10).replace(tzinfo=None)
    learning._insert(s.db, "example:practice:pending", "practice_pending", end, METHOD, dict(
        world_id=s.world_id, started_at=at(9, 30).replace(tzinfo=None).isoformat(),
        ended_at=end.isoformat(), domain="art", question=TITLE, action=METHOD,
        occurred_location="书桌", event="画画", quote="观察纸面", recent=True))
    rig.models.chat.side_effect = [response(state="progress", experience=FIRST, next="重画一次"),
                                   response(**TRIAL)]
    await learning.reflect_practice(s, at(10, 1))
    await learning.reflect_practice(s, at(10, 2))
    g = latest(rig)
    assert g["lesson"]["op"] == "try" and rig.models.chat.await_count == 2
    assert not await views.review(s, g["view_source"], at(11))
    assert TRIAL["choice"] in interests.brief(s, planning=True)[0]["view"]
    assert TRIAL["choice"] in interests.relevant(s, TITLE)
    assert "重画一次" not in interests.relevant(s, TITLE, observation=True)
    assert not interests.relevant(s, "晚餐")
    params = dict(view_id=g["lesson"]["id"], revision=g["revision"])
    for op in ("mute_view", "restore_view"):
        await edit_interest(rig, InterestChange(op=op, **params), world="")
        assert ("view" in latest(rig)) == (op == "restore_view")
        assert latest(rig)["result"] == g["result"]
    assert interests.apply(s, at(11), dict(op="redirect", revision=g["revision"], next="尝试干画法"), manual=True)
    with pytest.raises(HTTPException) as err:
        await edit_interest(rig, InterestChange(op="restore_view", **params), world="")
    assert err.value.status_code == 409
    assert not latest(rig).get("view") and not latest(rig).get("lesson")
    assert rig.models.chat.await_count == 2


async def test_counterexample_and_drop(rig):
    start(rig)
    s = rig.memory
    first = attempt(rig)
    rig.models.chat.return_value = response(**TRIAL)
    assert await views.review(s, first, at(10))
    second = attempt(rig, 11, SECOND)
    rig.models.chat.return_value = response(op="support", previous_id=first, quote="边缘很自然", choice="随便画")
    assert await views.review(s, second, at(11))
    assert TRIAL["choice"] in latest(rig)["view"]
    third = attempt(rig, 12, FAIL, "failed")
    assert "view" not in latest(rig)
    rig.models.chat.return_value = response(op="revise", previous_id=second, quote="树枝全洇成一片",
                                           when="慢吸水的纸", choice="等纸干透后试笔")
    assert await views.review(s, third, at(12))
    assert "纸干透" in interests.brief(s)[0]["view"]
    fourth = attempt(rig, 13, "太干了，落笔后有硬边。", "failed")
    rig.models.chat.return_value = response(op="drop", previous_id=third, quote="有硬边")
    assert await views.review(s, fourth, at(13))
    assert "view" not in latest(rig)
    assert [h["lesson"]["op"] for h in latest(rig)["history"][1:]] == ["try", "support", "revise", "drop"]
    assert not s.db.scalar("SELECT count(*) FROM life_events WHERE kind='interest_view' AND shareable=1")


@pytest.mark.parametrize("case", ["unsupported", "stale", "overlap", "duplicate", "failed", "invalid", "off", "short", "unconfirmed", "muted", "game"])
async def test_no_false_reinforcement(rig, case):
    s = rig.memory
    start(rig)
    first = attempt(rig)
    rig.models.chat.return_value = response(**TRIAL)
    assert await views.review(s, first, at(10))
    g = latest(rig)
    if case == "muted":
        assert views.toggle(s, g["revision"], g["lesson"]["id"], use=False)
    if case == "off":
        s.settings.interest_views_enabled = False
        assert "view" not in interests.brief(s)[0]
    if case == "game":
        s.settings.resource_game_mode = True
    second = attempt(rig, 11, FIRST if case == "duplicate" else SECOND,
                     "failed" if case == "failed" else "progress",
                     minutes={"overlap": 80, "short": 2}.get(case, 20),
                     scope="unconfirmed" if case == "unconfirmed" else "role_simulation")

    async def decide(slot, messages, **kwargs):
        data = json.loads(messages[-1]["content"])
        if case == "stale":
            assert interests.apply(s, at(11), dict(op="pause", revision=latest(rig)["revision"]), manual=True)
        return response(op="support", previous_id=-1 if case == "invalid" else first,
                        quote="不存在" if case == "unsupported" else data["current"]["result"])

    rig.models.chat.side_effect = decide
    assert not await views.review(s, second, at(11))
    assert rig.models.chat.await_count == (1 if case in {"game", "off", "short", "unconfirmed"} else 2)
    assert "view" not in latest(rig)
    assert s.db.scalar("SELECT COUNT(*) FROM life_events WHERE kind='interest_view'") == 1


async def test_link_through_reading_without_repeating_title(rig):
    s = rig.memory
    start(rig)
    rev = latest(rig)["revision"]
    read = add_event(rig, "reading_found", "读了水彩树影的画法", at(10), reading_id="paper")
    assert interests.apply(s, at(10), dict(op="study", revision=rev, evidence_id=read),
                           offered=[dict(revision=rev)])
    assert not await views.review(s, read, at(10))
    action = "等纸面微湿后叠色"
    eid = add_event(rig, "practice_finished", action, at(11), action=action, outcome="progress",
                    phase_result=FIRST, started_at=at(10, 30).isoformat(), reading_id="paper",
                    result_scope="role_simulation", from_review=False)
    assert interests.link_practice(s, at(11), eid, action, "progress", "")
    rig.models.chat.return_value = response(**TRIAL)
    assert await views.review(s, eid, at(11))
    assert latest(rig)["view_source"] == eid
    assert rig.models.chat.await_count == 1


async def test_manual_evidence_cannot_bypass_independent_review(rig):
    s = rig.memory
    start(rig)
    eid = add_event(rig, "practice_finished", METHOD, at(10), action=METHOD,
                    outcome="progress", phase_result=FIRST, result_scope="role_simulation",
                    started_at=at(9, 30).isoformat())
    goals = interests.brief(s, [dict(id=eid, kind="practice_finished", at=at(10).isoformat(), note=METHOD)])
    decision = dict(op="progress", revision=goals[0]["revision"], evidence_id=eid, view="提前认定有用")
    assert interests.apply(s, at(10), decision, offered=goals)
    rig.models.chat.return_value = response(op="skip")
    assert not await views.review(s, eid, at(10))
    assert "view" not in latest(rig)
    assert latest(rig)["result"] == METHOD
