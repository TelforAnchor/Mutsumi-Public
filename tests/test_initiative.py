"""Isolated life windows, contact delivery and media gating."""
import json
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

from test_audit_runtime import contact_runtime  # noqa: F401
from test_phase3_director_autonomy import DAY, add_event, response, rig  # noqa: F401

from app.companion import autonomy, initiative, learning
from app.life.director import carryover_threads, history
from app.services import AppContext


def enable(ctx):
    ctx.settings.initiative_enabled = True
    ctx.settings.proactive_schedule_enabled = True
    ctx.settings.proactive_schedule_times = "08:00,12:00,14:00,18:00,23:00"
    ctx._parse_schedule_times = AppContext._parse_schedule_times


def test_daily_plan_survives_restart_and_respects_switches(rig):  # noqa: F811
    enable(rig)
    rig.settings.proactive_enabled = True
    first = initiative.schedule(rig, DAY)
    assert first == initiative.schedule(rig, DAY + timedelta(hours=3))
    assert len([x for x in first if x["kind"] == "contact"]) == 5
    assert len([x for x in first if x["kind"] == "read"]) == 10
    assert len([x for x in first if x["kind"] == "moment"]) == 6
    rig.settings.initiative_read_checks = 0
    rig.settings.moments_enabled = False
    assert {x["kind"] for x in initiative.schedule(rig, DAY)} == {"contact"}


async def test_independent_window_is_not_gated_by_contact_or_regular_pass(rig, monkeypatch):  # noqa: F811
    enable(rig)
    rig.settings.initiative_post_checks = 0
    rig.settings.proactive_enabled = False
    slot = initiative.schedule(rig, DAY)[0]
    now = datetime.fromtimestamp(slot["start"], DAY.tzinfo)
    rig.time.now = now
    role = SimpleNamespace(availability="busy", phase={}, character=SimpleNamespace(activity="画画", location="美术室"))
    rig.models.chat.return_value = response(action="glance", query="颜料为什么开裂", reason="看到裂纹")
    browse = AsyncMock(return_value={"ok": True})
    monkeypatch.setattr(learning, "autonomous_read", browse)
    assert not await initiative.tick(rig, now, role)
    role.availability = "break"
    assert "已阅读" in await initiative.tick(rig, now, role)
    assert not await initiative.tick(rig, now + timedelta(minutes=1), role)
    assert browse.await_count == 1
    assert initiative.report(rig, now)["recent"][0]["status"] == "已阅读"
    assert "relationship" not in json.loads(rig.models.chat.await_args.args[1][1]["content"])


async def test_window_chooses_real_material_and_image_once(rig):  # noqa: F811
    enable(rig)
    eid = add_event(rig, "personal_moment", "窗户上的一只纸船", DAY, photo_worthy=True)
    gen = AsyncMock(return_value={"ok": True, "picture_key": "boat"})
    rig.image_gen = SimpleNamespace(usage_today=lambda _: {"canAutoGenerate": True}, generate=gen)
    rig.models.chat.side_effect = [response(action="image", id=eid), response(text="还立着。", wants_image=False)]
    assert (await initiative.share(rig, DAY, None))[0] == "已发图文"
    assert (await initiative.share(rig, DAY, None))[0] == "暂缓"
    assert gen.await_count == 1
    assert not rig.moments.life_candidates(DAY)


async def test_failure_keeps_clean_caption(rig):  # noqa: F811
    enable(rig)
    eid = add_event(rig, "personal_moment", "桌边的旧杯子", DAY)
    rig.image_gen = SimpleNamespace(usage_today=lambda _: {"canAutoGenerate": True},
                                    generate=AsyncMock(return_value={"ok": False}))
    rig.models.chat.side_effect = [response(action="image", id=eid), response(text="缺了一小块。")]
    status, why = await initiative.share(rig, DAY, None)
    assert status == "已发文字" and "生图" in why
    assert rig.moments.list_posts()[0]["text"] == "缺了一小块。"


async def test_window_contact_uses_quota_and_does_not_fire_twice(contact_runtime):  # noqa: F811
    ctx, api, model, time, due, link = contact_runtime
    enable(ctx)
    ctx.settings.initiative_read_checks = ctx.settings.initiative_post_checks = 0
    ctx.settings.proactive_schedule_times = "18:00"
    slot = initiative.schedule(ctx, due)[0]
    time.now = datetime.fromtimestamp(slot["start"], due.tzinfo)
    role = SimpleNamespace(availability="free")
    assert "浮动" in await ctx._job_contact_schedule()
    assert "已联系" in await initiative.tick(ctx, time.now, role)
    assert not await initiative.tick(ctx, time.now, role)
    assert ctx.memory.store.proactive_sent_today(ctx.clock.day_start_epoch()) == 1
    assert api.get("/api/proactive/status").json()["initiative"]["recent"][0]["status"] == "已联系"
    assert model.await_count == 1


async def test_relationship_enters_first_decision_and_expired_tasks_leave_it(contact_runtime):  # noqa: F811
    ctx, api, model, time, due, _ = contact_runtime
    enable(ctx)
    ctx.settings.initiative_read_checks = ctx.settings.initiative_post_checks = 0
    ctx.settings.proactive_schedule_enabled = False
    time.now = due
    stack = ctx.memory
    old = due - timedelta(days=1)
    stack.db.execute("INSERT INTO companion_tasks(world_id,operation_id,reason,at,status,created_at)"
                     " VALUES(?,?,?,?,'ready',?)", (stack.world_id, "old", "昨晚的事", old.timestamp(), old.isoformat()))
    stack.db.set_meta("portrait:" + stack.world_id, json.dumps({"summary": "喜欢看星星"}))
    model.return_value = response(action="pass", reason="还在上课")
    assert await autonomy.check(ctx) == "pass"
    facts = json.loads(model.await_args.args[1][1]["content"])
    assert "喜欢看星星" not in facts["contact"]["relationship"]["impression"]
    assert not facts["contact"]["ready_intentions"]
    assert stack.db.scalar("SELECT COUNT(*) FROM companion_tasks WHERE operation_id='old'") == 1


def test_closed_thought_does_not_return(rig):  # noqa: F811
    eid = add_event(rig, "autonomy_note", "窗边那只折纸船浮起来了吗", DAY)
    assert carryover_threads(history(rig.memory, DAY)[0])
    add_event(rig, "note_closed", "已解决", DAY, continues_event_id=eid)
    assert not carryover_threads(history(rig.memory, DAY)[0])


async def test_contact_brief_repairs_one_candidate(contact_runtime):  # noqa: F811
    ctx, _, model, time, due, _ = contact_runtime
    time.now = due
    model.side_effect = [
        response(action="contact_brief", topic="纸船", reason="想问问"),
        response(text="今天换了纸，船没有歪。" * 9,
                 contact=dict(send=True, next_at=(due + timedelta(hours=1)).isoformat(), reason="晚一点")),
        response(text="换了纸，这次没歪。"),
    ]
    await autonomy.check(ctx)
    assert ctx.memory.db.scalar("SELECT count(*) FROM contact_attempts") == 1
    assert ctx.memory.db.scalar("SELECT text FROM contact_attempts") == "换了纸，这次没歪。"


async def test_window_settings_can_be_saved_and_disabled(contact_runtime):  # noqa: F811
    ctx, api, model, time, due, _ = contact_runtime
    payload = {"initiative_enabled": True, "initiative_read_checks": 6, "initiative_post_checks": 2}
    assert api.put("/api/config", json={"values": payload}).json()["ok"]
    assert ctx.settings.initiative_enabled
    status = api.get("/api/proactive/status").json()["initiative"]
    assert status["enabled"] and status["readChecks"] == 6 and status["postChecks"] == 2
    assert api.put("/api/config", json={"values": {"initiative_enabled": False}}).json()["ok"]
    assert not ctx.settings.initiative_enabled


async def test_end_related_hooks_preserves_source_and_closes_whole_group(rig):  # noqa: F811
    for ending in ("呢", "了没有", "还在窗台上吗"):
        eid = add_event(rig, "autonomy_note", "窗边那只彩纸叠的小船还浮在水上吗" + ending, DAY)
    assert len(carryover_threads(history(rig.memory, DAY)[0])) == 1
    rig.models.chat.return_value = response(action="close_note", continues_event_id=eid)
    assert await autonomy.check(rig) == "close_note"
    assert not carryover_threads(history(rig.memory, DAY)[0])
    assert rig.memory.db.scalar("SELECT count(*) FROM life_events WHERE kind='autonomy_note'") == 3


async def test_no_read_while_game_and_recheck_after_interruption(rig, monkeypatch):  # noqa: F811
    enable(rig)
    rig.settings.initiative_post_checks = 0
    role = SimpleNamespace(availability="free")
    now = datetime.fromtimestamp(initiative.schedule(rig, DAY)[0]["start"], DAY.tzinfo)
    run = AsyncMock(side_effect=[("改期", "会话介入"), ("略过", "休息")])
    monkeypatch.setattr(initiative, "explore", run)
    rig.settings.resource_game_mode = True
    assert not await initiative.tick(rig, now, role)
    rig.settings.resource_game_mode = False
    assert "改期" in await initiative.tick(rig, now, role)
    assert not await initiative.tick(rig, now + timedelta(minutes=2), role)
    assert "略过" in await initiative.tick(rig, now + timedelta(minutes=6), role)
    assert not await initiative.tick(rig, now + timedelta(minutes=8), role)


def test_search_ignores_sensitive_inputs():
    context = {"relationship": {"recent": [{"text": "不应该转给公开搜索框的私人内容"}]}}
    assert not initiative.allowed_search("不应该转给公开搜索框的私人内容", context)
    assert not initiative.allowed_search("请查 123456789", {})
    assert initiative.allowed_search("竹子开花之后会怎样", context)
