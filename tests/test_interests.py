from datetime import timedelta

import pytest
from fastapi import HTTPException
from test_phase3_director_autonomy import DAY, add_event, at, response, rig  # noqa: F401

from app.admin.life_api import InterestChange, edit_interest
from app.companion import autonomy
from app.life import interests
from app.life.director import history


def test_only_fresh_private_evidence_advances(rig):  # noqa: F811
    stack = rig.memory
    title = "观察窗边的薄荷"
    add_event(rig, "personal_moment", title, DAY)
    assert interests.apply(stack, DAY, dict(op="start", title=title))
    assert not interests.apply(stack, DAY, dict(op="start", title="继续" + title))
    now = DAY + timedelta(minutes=20)
    add_event(rig, "practice_finished", title, now, world_id="wrong")
    add_event(rig, "practice_finished", "重新洗了画笔", now)
    add_event(rig, "reading_found", title, now)
    assert not interests.brief(stack, history(stack, now)[0])[0]["evidence"]
    eid = add_event(rig, "practice_finished", "窗边的薄荷还没有生根。", now, outcome="unchanged")
    offer = interests.brief(stack, history(stack, now)[0])
    change = dict(op="finished", revision=offer[0]["revision"], evidence_id=eid)
    assert not interests.apply(stack, now, dict(change, evidence_id=eid + 1), offered=offer)
    change.update(op="progress")
    assert interests.apply(stack, now, change, offered=offer)
    assert not interests.apply(stack, now, change, offered=offer)
    assert interests.snapshot(stack)[0]["stalls"] == 1
    assert interests.snapshot(stack)[0]["status"] == "暂时没变化"
    assert "没有生根" in interests.relevant(stack, "窗边的薄荷呢")
    assert not interests.relevant(stack, "上周六窗边的薄荷呢")
    assert not interests.relevant(stack, "今天吃什么")
    assert not stack.db.scalar("SELECT COUNT(*) FROM life_events WHERE kind='personal_goal' AND shareable")


async def test_manual_pause_wins_and_stale_revision_fails(rig):  # noqa: F811
    stack = rig.memory
    await edit_interest(rig, InterestChange(op="start", title="练习折纸船"), "")
    active = interests.brief(stack)
    revision = active[0]["revision"]
    await edit_interest(rig, InterestChange(op="pause", revision=revision), "")
    with pytest.raises(HTTPException):
        await edit_interest(rig, InterestChange(op="stopped", revision=revision), "")
    assert not interests.apply(stack, DAY, dict(op="stopped", revision=revision), offered=active)
    assert not interests.brief(stack, planning=True)
    assert not interests.brief(stack)
    for op in ["resume", "stopped"]:
        await edit_interest(rig, InterestChange(op=op, revision=interests.snapshot(stack)[0]["revision"]), "")
    assert not interests.brief(stack, planning=True)
    assert len(interests.snapshot(stack)[0]["history"]) == 4


async def test_autonomy_creates_goal_in_free_time_only(rig):  # noqa: F811
    rig.models.chat.return_value = response(action="interest", goal={"op": "start", "title": "给旧相册做书签"})
    await autonomy.check(rig)
    assert not interests.snapshot(rig.memory)
    rig.time.now = next(at(h, 15) for h in (12, 18, 20, 21) if rig.memory.role_snapshot(at(h, 15)).availability == "free")
    assert await autonomy.check(rig) == "interest"
    assert interests.brief(rig.memory, planning=True)[0]["title"] == "给旧相册做书签"


def test_practice_links_once_without_autonomy_and_closes(rig):  # noqa: F811
    stack = rig.memory
    assert interests.apply(stack, DAY, dict(op="start", title="练习折纸船"))
    note = "折纸船这次浮起来了"
    now = DAY + timedelta(minutes=20)
    eid = add_event(rig, "practice_finished", note, now, outcome="finished")
    assert interests.link_practice(stack, now, eid, note, "finished", "")
    assert not interests.link_practice(stack, now, eid, note, "finished", "")
    assert not interests.brief(stack)
    assert "完成" in interests.relevant(stack, "折纸船怎么样了")
