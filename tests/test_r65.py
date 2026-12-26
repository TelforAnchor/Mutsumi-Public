import json
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from test_phase3_director_autonomy import DAY, add_event, at, response, rig  # noqa: F401

# Shared integration fixture.
# ruff: noqa: F811
from app.companion import autonomy, continuity, learning
from app.life import interests

QUOTE = "从轮廓的空隙开始观察"
THOUGHT = "空出来的那一块，好像也有形状。"


def arrange(ctx, source="web", when=DAY):
    ctx.settings.event_autonomy_enabled = ctx.settings.schedule_reading_enabled = True
    stack = ctx.memory
    raw = json.dumps(dict(origin="autonomous", source=source,
                          pages=[dict(extract=QUOTE + "，再尝试画出负形。", url="https://example.org/art")]))
    rid = stack.db.execute("INSERT INTO companion_readings(world_id,query,at,content) VALUES(?,?,?,?)",
                           (stack.world_id, "素描的负形", when.timestamp(), raw)).lastrowid
    eid = add_event(ctx, "reading_found", "扫了一眼素描的负形", when, reading_id=rid, depth="glance")
    ctx.models.chat.return_value = response(keep=True, thought=THOUGHT, quote=QUOTE, try_later=True,
        goal=dict(title="窗框之间的形状", why="想看看留白的轮廓", next="画一扇窗"))
    return stack, eid


async def test_saved_source_to_later_trial_and_result(rig, monkeypatch):
    s, eid = arrange(rig)
    await continuity.consider(rig, s.role_snapshot(DAY), DAY, lambda: True)
    assert continuity.sharing_cue(s, DAY)["source_id"] == eid
    assert len(continuity.journal(s, DAY)) == 1
    assert interests.snapshot(s)[0]["source_id"] == eid
    await continuity.consider(rig, s.role_snapshot(DAY), DAY, lambda: True)
    assert rig.models.chat.await_count == 1
    assert not s.db.scalar("SELECT COUNT(*) FROM life_events WHERE kind LIKE 'practice_%'")
    phase = dict(phase_id="draw", start="13:00", end="14:00", event="素描", location="家里", result_text="旧日程的结果")
    role = SimpleNamespace(phase=phase, plan=dict(date=DAY.date().isoformat(), template_id="trial"), key="art",
                           character=SimpleNamespace(activity="素描", location="家里"))
    rig.time.now = at(13, 10)
    monkeypatch.setattr(s, "role_snapshot", lambda now: role)
    rig.models.chat.return_value = response(quote=QUOTE, action="勾勒空隙")
    assert "已开始" in await continuity.try_previous(s, role, rig.time.now, None)
    assert learning.practice_in_progress(s, role) == "勾勒空隙"
    assert not await continuity.try_previous(s, role, rig.time.now, None)
    assert not interests.snapshot(s)[0]["result"]
    ended = at(14).replace(tzinfo=None)
    learning.finish(s.db, f"schedule:{DAY.date()}:trial:draw", phase, ended, True)
    rig.models.chat.return_value = response(state="unchanged", experience="这次的边缘还是有点挤。")
    await learning.reflect_practice(s, at(14))
    goal = interests.snapshot(s)[0]
    assert goal["stalls"] == 1 and "还是有点挤" in goal["result"]
    assert "旧日程" not in goal["result"]
    assert s.db.scalar("SELECT count(*) FROM companion_readings") == 1
    assert not s.db.scalar("SELECT count(*) FROM messages")


@pytest.mark.parametrize("case", ["off", "watch", "game", "private", "bad_quote", "interrupted", "stale", "drop"])
async def test_no_false_interests(rig, case):
    s, _ = arrange(rig, "shared_document" if case == "private" else "web",
                   DAY - timedelta(days=5) if case == "stale" else DAY)
    if case == "off":
        rig.settings.autonomy_continuity = False
    if case == "watch":
        rig.settings.companion_watch_enabled = True
    if case == "game":
        rig.settings.resource_game_mode = True
    if case == "bad_quote":
        rig.models.chat.return_value = response(keep=True, thought="试一试", quote="原文没有的做法")
    if case == "drop":
        rig.models.chat.return_value = response(keep=False)
    await continuity.consider(rig, s.role_snapshot(DAY), DAY, lambda: case != "interrupted")
    assert not continuity.journal(s, DAY)
    assert not interests.snapshot(s)
    if case not in {"bad_quote", "drop"}:
        rig.models.chat.assert_not_called()


async def test_real_idle_route_separates_private_from_outward(rig):
    s, _ = arrange(rig)
    rig.time.now = next(at(h, 15) for h in (12, 18, 20, 21) if s.role_snapshot(at(h, 15)).availability == "free")
    rig.models.chat.side_effect = [rig.models.chat.return_value, response(action="pass", reason="只想自己留着")]
    assert await autonomy.check(rig) == "pass"
    assert len(continuity.journal(s, rig.time.now)) == 1
    assert len(interests.snapshot(s)) == 1
    assert not s.db.scalar("SELECT count(*) FROM moments_posts")
    assert not s.db.scalar("SELECT count(*) FROM messages")


@pytest.mark.parametrize("choose", ["contact_brief", "pass"])
async def test_later_private_decision_never_posts(rig, monkeypatch, choose):
    from app.proactive import contact
    s, _ = arrange(rig)
    await continuity.consider(rig, s.role_snapshot(DAY), DAY, lambda: True)
    rig.time.now = next(at(h, 15) for h in (12, 18, 20, 21) if s.role_snapshot(at(h, 15)).availability == "free")
    rig.settings.proactive_enabled = True
    rig._can_deliver = lambda: True
    target = SimpleNamespace(key="private:42", world_id=s.world_id)
    rig.access = SimpleNamespace(owner=lambda: target, proactive_targets=lambda: [target], proactive_quota=lambda _: 5)
    rig.proactive = SimpleNamespace()
    contact.initialize(s, target.key, DAY, 0)
    fake = AsyncMock(return_value=SimpleNamespace(details={}, decision=SimpleNamespace(should=True), sent=True))
    monkeypatch.setattr(contact, "run", fake)
    rig.models.chat.return_value = response(action=choose, reason="刚好有空", topic="窗框的形状")
    assert await autonomy.check(rig) == choose
    assert fake.await_count == (1 if choose == "contact_brief" else 0)
    assert not continuity.sharing_cue(s, rig.time.now)
    assert not s.db.scalar("SELECT count(*) FROM moments_posts")
    assert not s.db.scalar("SELECT count(*) FROM messages")
    assert "experience" in json.loads(rig.models.chat.await_args.args[1][1]["content"])


async def test_input_during_reflection_drops_delayed_result(rig):
    stack, _ = arrange(rig)
    valid = True

    async def interrupted(*args, **kwargs):
        nonlocal valid
        valid = False
        return response(keep=True, thought=THOUGHT, quote=QUOTE)

    rig.models.chat.side_effect = interrupted
    await continuity.consider(rig, stack.role_snapshot(DAY), DAY, lambda: valid)
    assert not continuity.journal(stack, DAY)
    assert not interests.snapshot(stack)


async def test_model_chosen_return_is_once_and_contact_only(rig):
    from app.proactive import contact

    rig.settings.event_autonomy_enabled = rig.settings.proactive_enabled = True
    rig._can_deliver = lambda: True
    target = SimpleNamespace(key="private:42", world_id=rig.memory.world_id)
    rig.access = SimpleNamespace(owner=lambda: target, proactive_targets=lambda: [target], proactive_quota=lambda _: 5)
    contact.initialize(rig.memory, target.key, DAY - timedelta(hours=1), 0)
    rig.models.chat.return_value = response(action="pass", next_minutes=2, reason="稍后想想")
    assert await autonomy.check(rig) == "pass"
    rig.time.now += timedelta(minutes=2)
    assert await autonomy.check(rig) == "pass"
    options = json.loads(rig.models.chat.await_args.args[1][1]["content"])["options"]
    assert set(options) == {"contact_brief", "contact_full", "pass"}
    rig.time.now += timedelta(minutes=2)
    assert "等待" in await autonomy.check(rig)
