"""One simulated week with the real scheduler and event store, no outgoing channel."""
import json
from datetime import timedelta
from types import SimpleNamespace

import pytest
from test_phase3_director_autonomy import DAY, at, response, rig  # noqa: F401
from test_r65 import QUOTE, arrange
from test_r88 import check, free

from app.companion import continuity, learning
from app.life import interests, threads
from app.life.timeline import settle

# ruff: noqa: F811
TITLE = "窗框之间的形状"
ACTION = "用铅笔描出窗框旁空白的轮廓"


def latest(rig):
    return interests.snapshot(rig.memory)[0]


def evening(rig, offset):
    rig.time.now = now = at(18, 10) + timedelta(days=offset)
    day = now.date().isoformat()
    plan = dict(date=day, template_id="art_home", phases=[
        dict(phase_id="evening", start="17:30", end="22:30", event="自由活动", location="家中", is_free=True)])
    rig.memory.db.execute("INSERT OR REPLACE INTO life_day_plans VALUES('default',?,'art_home',1,?,'','')",
                          (day, json.dumps(plan)))
    return now


async def setup_week(rig):
    free(rig)
    rig.settings.autonomy_continuity = True
    rig.settings.moments_enabled = True
    rig.time.now = DAY
    s, eid = arrange(rig)
    await continuity.consider(rig, s.role_snapshot(DAY), DAY, lambda: True)
    assert latest(rig)["source_id"] == eid and latest(rig)["reading_id"]
    assert "无对话送达记录" in latest(rig)["research_sharing"]
    return s


async def schedule(rig, day):
    now = evening(rig, day)
    g = latest(rig)
    rig.models.chat.return_value = response(action="shift", activity="在窗边画素描", minutes=22,
                                           reason="想看看留白", goal_revision=g["revision"])
    assert await check(rig) == "shift"
    rig.time.now = now + timedelta(minutes=1)
    role = rig.memory.role_snapshot(rig.time.now)
    assert role.phase["adjustment"]["goal_revision"] == g["revision"]
    assert interests.foreground([g], role)["revision"] == g["revision"]
    return role


async def test_week_from_reading_to_private_trial_post_and_stop(rig):
    s = await setup_week(rig)
    for day in (1, 3):
        role = await schedule(rig, day)
        rig.models.chat.return_value = response(quote=QUOTE, action=ACTION)
        assert "已开始" in await check(rig)
        assert learning.practice_in_progress(s, role) == ACTION
        before = rig.models.chat.await_count
        rig.time.now += timedelta(minutes=2)
        await check(rig)
        assert rig.models.chat.await_count == before
        rig.time.now += timedelta(minutes=20)
        settle(s, rig.time.now)
        rig.models.chat.side_effect = [
            response(state="progress" if day == 1 else "failed",
                     experience="窗框旁的留白终于看清了。" if day == 1 else "这次轮廓全歪了。",
                     next="换张大纸再试"),
            response(op="skip")]
        await learning.reflect_practice(s, rig.time.now)
        rig.models.chat.side_effect = None
        g = latest(rig)
        assert g["history"][-1]["op"] == ("progress" if day == 1 else "failed")
        assert g["result_sharing"] == "无对话送达记录"
        if day == 1:
            eid = g["history"][-1]["evidence_id"]
            now = evening(rig, 2)
            event = next(e for e in rig.moments.life_candidates(now) if e["id"] == eid)
            assert "换张大纸" not in event["note"]
            rig.models.chat.return_value = response(text="昨天画的窗框，旁边的留白终于看清了。",
                                                   event_id=eid, wants_image=False)
            result = await rig.moments.maybe_post_moment(now, kind="life", event_id=eid, mode="brief")
            assert result["ok"], result.get("reason")
            assert latest(rig)["result_sharing"] == "已发动态 · 无对话送达记录"
            assert "已发动态" not in latest(rig)["research_sharing"]
            assert not s.db.scalar("SELECT shared FROM life_events WHERE id=?", (eid,))
            assert "不预设" in interests.relevant(s, TITLE)
    now = evening(rig, 4)
    rig.models.chat.return_value = response(action="interest", goal=dict(op="stopped",
                                           revision=latest(rig)["revision"], why="暂时不想画了"))
    assert await check(rig) == "interest"
    assert latest(rig)["state"] == "closed"
    for day in (5, 6):
        now = evening(rig, day)
        assert not interests.brief(s, planning=True)
        rig.models.chat.return_value = response(action="pass")
        await check(rig)
    assert s.db.scalar("SELECT COUNT(*) FROM life_events WHERE kind='practice_finished'") == 2
    assert not s.db.scalar("SELECT COUNT(*) FROM messages")
    assert s.db.scalar("SELECT COUNT(*) FROM moments_posts") == 1


@pytest.mark.parametrize("case", ["pause", "decline", "disabled", "inflight", "game", "watch", "quote"])
async def test_slot_does_not_manufacture_experience(rig, case):
    s = await setup_week(rig)
    await schedule(rig, 1)

    def pause():
        assert interests.apply(s, rig.time.now, dict(op="pause", revision=latest(rig)["revision"]), manual=True)

    if case == "pause":
        pause()
    if case == "disabled":
        s.settings.schedule_reading_enabled = False
    if case == "game":
        s.settings.resource_game_mode = True
    if case == "watch":
        s.settings.companion_watch_enabled = True

    async def choose(*args, **kwargs):
        if case == "inflight":
            pause()
        return response() if case == "decline" else response(quote="没有此句" if case == "quote" else QUOTE, action=ACTION)

    rig.models.chat.side_effect = choose
    await check(rig)
    await check(rig)
    rig.time.now += timedelta(minutes=25)
    settle(s, rig.time.now)
    assert not s.db.scalar("SELECT COUNT(*) FROM life_events WHERE kind LIKE 'practice_%'")
    assert not latest(rig)["result"]


async def test_receipt_only_for_confirmed_offered_complete_replies(rig):
    s = await setup_week(rig)
    eid = latest(rig)["source_id"]
    s.db.execute("UPDATE life_events SET shareable=1 WHERE id=?", (eid,))
    turn = SimpleNamespace(reply=SimpleNamespace(material_ids=[eid], outgoing_bubbles=lambda: ["看了", "素描"]),
                           delivery_meta={}, context_manifest={})
    for status, offered, text in [("unknown", [eid], "看了\n素描"), ("confirmed", [], "看了\n素描"),
                                  ("confirmed", [eid], "看了")]:
        turn.delivery_meta["delivery_status"] = status
        turn.context_manifest["offered_materials"] = offered
        threads.record_reply_materials(s.db, turn, text, DAY)
        assert not s.db.scalar("SELECT shared FROM life_events WHERE id=?", (eid,))
    threads.mark_shared(s.db, [eid])
    assert "无对话送达记录" in latest(rig)["research_sharing"]
    for _ in range(2):
        threads.record_reply_materials(s.db, turn, "看了\n素描", DAY)
    assert latest(rig)["research_sharing"] == "对话已送达"
    assert s.db.scalar("SELECT COUNT(*) FROM life_events WHERE kind='material_delivered'") == 1



async def test_confirming_practice_does_not_confirm_its_source(rig):
    s = await setup_week(rig)
    await schedule(rig, 1)
    rig.models.chat.return_value = response(quote=QUOTE, action=ACTION)
    assert "已开始" in await check(rig)
    rig.time.now += timedelta(minutes=24)
    settle(s, rig.time.now)
    rig.models.chat.side_effect = [response(state="progress", experience="留白清晰了。"), response(op="skip")]
    await learning.reflect_practice(s, rig.time.now)
    eid = latest(rig)["history"][-1]["evidence_id"]
    offered = []
    s.life_block(query=TITLE, offered=offered)
    assert eid in offered
    threads.record_delivery(s.db, [eid], rig.time.now)
    assert latest(rig)["research_sharing"] == "无对话送达记录"
    assert "已在对话中直接向他提过这次实践" in interests.relevant(s, TITLE)
    assert "是否已读未知" in interests.relevant(s, TITLE)
    assert "提过这篇资料" not in interests.relevant(s, TITLE)


async def test_paused_goal_does_not_absorb_late_result(rig):
    s = await setup_week(rig)
    await schedule(rig, 1)
    rig.models.chat.return_value = response(quote=QUOTE, action=ACTION)
    assert "已开始" in await check(rig)
    assert interests.apply(s, rig.time.now, dict(op="pause", revision=latest(rig)["revision"]), manual=True)
    rig.time.now += timedelta(minutes=24)
    settle(s, rig.time.now)
    rig.models.chat.return_value = response(state="progress", experience="留白清晰了。")
    await learning.reflect_practice(s, rig.time.now)
    assert latest(rig)["state"] == "paused" and not latest(rig)["result"]
    assert s.db.scalar("SELECT COUNT(*) FROM life_events WHERE kind='practice_finished'") == 1


@pytest.mark.parametrize("invalid", [False, True])
async def test_single_trial_without_opening_a_goal(rig, invalid):
    free(rig)
    rig.time.now = DAY
    s, _ = arrange(rig)
    s.settings.autonomy_continuity = s.settings.autonomy_curiosity_traces = True
    rig.models.chat.return_value = response(keep=False)
    await continuity.consider(rig, s.role_snapshot(DAY), DAY, lambda: True)
    now = evening(rig, 1)
    rid = continuity.prompt_sparks(s, now)[0]["id"]
    rig.models.chat.return_value = response(action="shift", reading_id=rid + int(invalid),
                                           activity="在窗边画素描", minutes=15, reason="试试刚读到的画法")
    await check(rig)
    rig.time.now += timedelta(minutes=1)
    if invalid:
        assert not s.role_snapshot(rig.time.now).phase.get("adjustment")
        return
    assert s.role_snapshot(rig.time.now).phase["adjustment"]["reading_id"] == rid
    rig.models.chat.return_value = response(quote=QUOTE, action=ACTION)
    assert "已开始" in await check(rig)
    rig.time.now += timedelta(minutes=16)
    settle(s, rig.time.now)
    rig.models.chat.return_value = response(state="failed", experience="边线有点挤。")
    await learning.reflect_practice(s, rig.time.now)
    assert s.db.scalar("SELECT COUNT(*) FROM life_events WHERE kind='practice_finished'") == 1
    assert not continuity.available_method(s, rid)
    assert not interests.snapshot(s)
    assert not s.db.scalar("SELECT COUNT(*) FROM messages")
