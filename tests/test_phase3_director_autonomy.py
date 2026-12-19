"""Daily draft causality and ordinary autonomous actions on the real state chain."""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import pytest

from app.admin.life_templates_api import day_plan, regenerate_day_plan
from app.admin.moments_api import moments_status
from app.companion import autonomy, learning, web_research
from app.companion.moments import MomentsService
from app.config import Settings
from app.core.clock import Clock
from app.life.director import draft_day, history, seasonal_seed
from app.life.runtime import LifeRuntime
from app.life.templates import get_plan
from app.llm.client import ChatResult
from app.memory.stack import build
from app.persona.loader import PersonaLoader
from app.proactive.contact import initialize, snapshot
from app.services import AppContext

DAY = datetime(2026, 12, 8, 9, 22, tzinfo=ZoneInfo("Asia/Shanghai"))


def at(hour, minute=0):
    return DAY.replace(hour=hour, minute=minute)


@pytest.fixture
def rig(tmp_path, db):
    settings = Settings(_env_file=None, data_dir=tmp_path, life_schedule_templates_enabled=True,
                        weather_enabled=False, proactive_enabled=False, companion_enabled=True)
    clock = Clock(settings.timezone, settings.sleep_start, settings.sleep_end, settings=settings)
    time = SimpleNamespace(now=DAY)
    clock.now = lambda: time.now
    models = SimpleNamespace(is_available=lambda slot: slot == "summarize", chat=AsyncMock())
    stack = build(settings=settings, clock=clock, models=models, db=db)
    ctx = SimpleNamespace(settings=settings, clock=clock, models=models, memory=stack, time=time,
                          persona=PersonaLoader(Path("app/persona")),
                          weather=SimpleNamespace(refresh=AsyncMock(), cached=lambda: None),
                          gateway=SimpleNamespace(busy=False), _stopping=False)
    ctx.moments = MomentsService(ctx)
    ctx.life = LifeRuntime(settings=settings, memory=stack, data_dir=tmp_path)
    return ctx


def response(**payload):
    return ChatResult(text=json.dumps(payload, ensure_ascii=False))


def candidate(phase_id, detail, **kwargs):
    return {"phase_id": phase_id, "detail": detail, "location": "", "availability": "free",
            "micro_hook": "明天还会在同一处吗", "photo_worthy": True} | kwargs


def add_event(rig, kind, note, at, **data):
    return rig.memory.db.execute(
        "INSERT INTO life_events(at,kind,note,created_at,details_json) VALUES(?,?,?,?,?)",
        (at.isoformat(), kind, note, at.isoformat(), json.dumps({"world_id": rig.memory.world_id, **data})),
    ).lastrowid


async def test_director_deduplicates_and_freezes_with_causal_conditions(rig):
    db = rig.memory.db
    for day in range(1, 8):
        add_event(rig, "meal_detail", "白萝卜" if day % 2 else "おでん", at(19).replace(day=day))
    thread = add_event(rig, "personal_moment", "捡起一段浅灰的棉线。", DAY - timedelta(days=1),
                       micro_hook="同一卷棉线还有多少")
    original = get_plan(db, rig.memory.world_id, DAY.date())
    msg = rig.memory.store.add_message("private:100", "user", "今晚给你做罗宋汤。")
    db.execute("UPDATE messages SET epoch=?,iso=? WHERE id=?",
               ((DAY - timedelta(minutes=10)).timestamp(), (DAY - timedelta(minutes=10)).isoformat(), msg))
    rig.models.chat.return_value = response(phases=[
        candidate("first", "把正在发生的这一段换掉。"),
        candidate("late_morning", "把卡纸的毛边压在讲义底下。", location="月之森教室"),
        candidate("lunch", "尝一口煮透的大根。", category="小菜"),
        candidate("afternoon", "把风吹到走廊的纸页用那段浅灰棉线绑进册子。", category="收拾纸页",
                  continues_event_id=thread),
        candidate("evening", "喝热汤。", pending_condition=msg),
        candidate("night", "给他发了条消息。"),
    ])
    plan = await draft_day(rig)
    phases = {p["phase_id"]: p for p in plan["phases"]}
    assert plan["director_status"] == "drafted"
    assert all(phases[p["phase_id"]] == p for p in original["phases"] if p["start"] <= "09:22")
    assert phases["late_morning"]["photo_worthy"] is True
    assert phases["late_morning"]["availability"] == "busy"
    assert phases["late_morning"]["location"] == "月之森教室"
    assert phases["late_morning"]["micro_hook"] == "明天还会在同一处吗"
    assert phases["rehearsal"]["location"] == "世田谷练音室"
    assert all("director_detail" not in phases[p] for p in ("lunch", "evening", "night"))
    assert plan["pending_condition"] == [{"ref": msg, "at": (DAY - timedelta(minutes=10)).isoformat(),
                                           "status": "awaiting_evidence"}]
    facts = json.loads(rig.models.chat.call_args.args[1][1]["content"])
    assert facts["repeated_categories"]["萝卜关东煮"] == 7
    assert facts["carryover_threads"][0]["hook"] == "同一卷棉线还有多少" and "月之森" in facts["canon"]
    assert "罗宋汤" not in json.dumps(facts, ensure_ascii=False)
    assert await draft_day(rig) == plan
    rig.models.chat.assert_awaited_once()
    assert db.scalar("SELECT COUNT(*) FROM life_events WHERE json_extract(details_json,'$.source')='daily_life_director'") == 0

    rig.time.now = at(13, 5)
    rig.life.tick()
    rig.models.chat.return_value = response(phases=[
        candidate("late_morning", "把上午的经历改掉。"),
        candidate("afternoon", "把正在发生的经历改掉。"),
        candidate("night", "收起暖气旁边晒干的围巾。"),
    ])
    redraft = (await regenerate_day_plan(rig, world="", date_text=""))["plan"]
    assert [p for p in redraft["phases"] if p["start"] <= "13:05"] == [
        p for p in plan["phases"] if p["start"] <= "13:05"]
    assert any(p.get("director_detail") == "收起暖气旁边晒干的围巾。" for p in redraft["phases"])
    view = await day_plan(rig, world="", date_text="")
    rows = {row["id"]: row for row in view["timeline"]}
    assert rows["late_morning"]["stage"] == "frozen" and rows["late_morning"]["director_drafted"]
    assert rows["late_morning"]["location"]["name"] == "月之森教室"
    assert rows["late_morning"]["availability"] == "busy" and rows["late_morning"]["photo_worthy"]
    assert rows["afternoon"]["stage"] == "current"
    assert rows["night"]["stage"] == "future" and rows["night"]["micro_hook"]
    assert view["repeated_categories"]["萝卜关东煮"] == 7
    assert any(item["id"] == thread for item in view["carryover_threads"])
    assert set(view["seasonal_seeds"]) == {"weather", "seasonal"}
    assert {"presence", "co_location", "location", "availability", "mood_baseline", "relationship_score"} <= view["current"].keys()
    rig.time.now = at(18)
    rig.life.tick()
    rig.life.tick()
    notes = db.query(
        "SELECT note,details_json FROM life_events WHERE json_extract(details_json,'$.source')='daily_life_director' ORDER BY id",
    )
    assert [n["note"] for n in notes] == ["把卡纸的毛边压在讲义底下。", "把风吹到走廊的纸页用那段浅灰棉线绑进册子。"]
    assert all(json.loads(n["details_json"])["photo_worthy"] for n in notes)
    assert not next(row for row in history(rig.memory, at(18))[0] if row["id"] == thread)["hook_open"]
    assert "浅灰棉线绑进册子" in rig.memory.life_block(query="最近看到的浅灰棉线呢？")
    assert "收起暖气旁边晒干的围巾" not in rig.memory.life_block(query="最近晒干的围巾呢？")
    assert [row["role"] for row in db.query("SELECT role FROM messages")] == ["user"]


async def test_director_no_model_and_boundary_during_drafting(rig):
    rig.models.is_available = lambda _: False
    await AppContext._job_life(rig)
    fallback = get_plan(rig.memory.db, rig.memory.world_id, DAY.date())
    assert fallback["director_status"] == "fallback" and rig.memory.role_snapshot().availability == "busy"
    rig.models.chat.assert_not_awaited()

    async def slow_draft(*args, **kwargs):
        rig.time.now = at(10, 1)
        return response(phases=[candidate("late_morning", "捏平了纸套的折边。"),
                                candidate("lunch", "橘子在桌面滚了半圈。")])

    rig.models.is_available = lambda _: True
    rig.models.chat.side_effect = slow_draft
    refreshed = await draft_day(rig, force=True)
    assert next(p for p in refreshed["phases"] if p["phase_id"] == "late_morning") == next(
        p for p in fallback["phases"] if p["phase_id"] == "late_morning")
    assert any(p.get("director_detail") == "橘子在桌面滚了半圈。" for p in refreshed["phases"])


async def test_director_persists_full_details_and_filters_private_content(rig):
    db = rig.memory.db
    msg = rig.memory.store.add_message("private:100", "user", "今晚给你做罗宋汤。")
    db.execute("UPDATE messages SET epoch=? WHERE id=?", ((DAY - timedelta(minutes=1)).timestamp(), msg))
    detail = "把迷你调音器夹到吉他琴头，其他拨片收回盒子。".ljust(160, "弦")
    hook = "迷你调音器换到吉他另一侧时，其他泛音也会变亮吗？".ljust(150, "音")
    activity = "吉他慢练".ljust(60, "弦")
    theme = "干冷的风吹过走廊，吉他弦的余振留到晚上。"
    rig.models.chat.return_value = response(day_theme=theme, phases=[
        candidate("late_morning", "男友端来饭。"),
        candidate("lunch", "只热了罗宋汤。"),
        candidate("afternoon", "写下功课。", micro_hook="发消息给"),
        candidate("after_school", "擦掉镜片上的雾。", activity="给你做汤"),
        candidate("evening", "窗台上压着一张纸。".ljust(260, "纸") + "发消息给你"),
        candidate("night", detail + "余", highlight=True, micro_hook=hook + "余", activity=activity + "余"),
    ])
    plan = await draft_day(rig)
    kwargs = rig.models.chat.await_args.kwargs
    assert (kwargs["timeout"], kwargs["retries"], kwargs["max_tokens"]) == (95, 1, 3600)
    drafted = [phase for phase in plan["phases"] if phase.get("director_detail")]
    [night] = drafted
    assert night["phase_id"] == "night"
    assert (night["director_detail"], night["micro_hook"], night["event"]) == (detail, hook, activity)
    assert plan["day_theme"] == theme
    assert get_plan(db, rig.memory.world_id, DAY.date())["day_theme"] == theme
    view = await day_plan(rig, world="", date_text="")
    assert view["day_theme"] == theme
    row = next(row for row in view["timeline"] if row["id"] == "night")
    assert (row["detail"], row["micro_hook"], row["activity"]) == (detail, hook, activity)


@pytest.mark.parametrize("theme", ["今晚男友端来饭，窗里留了一盏灯。", "整天都在等罗宋汤。"])
async def test_director_omits_private_theme_but_keeps_valid_phases(rig, theme):
    msg = rig.memory.store.add_message("private:100", "user", "今晚给你做罗宋汤。")
    rig.memory.db.execute("UPDATE messages SET epoch=? WHERE id=?", ((DAY - timedelta(minutes=1)).timestamp(), msg))
    rig.models.chat.return_value = response(day_theme=theme, phases=[
        candidate("lunch", "窗边留着一点雨痕。", pending_objects=["罗宋汤"]),
        candidate("night", "翻开画册时落下一小片枫叶。"),
    ])
    plan = await draft_day(rig)
    assert plan["director_status"] == "drafted"
    assert "day_theme" not in plan
    assert [phase["phase_id"] for phase in plan["phases"] if phase.get("director_detail")] == ["night"]


async def test_director_deduplicates_by_history_days_and_allows_third_person(rig):
    rig.models.chat.return_value = response(phases=[
        candidate("late_morning", "他带了饭。"),
        candidate("afternoon", "用铅笔描了一遍吉他和弦图。"),
        candidate("evening", "把吉他拨片盒里卷起的标签按平。"),
        candidate("night", "睡前收好靠在柜边的吉他。"),
    ])
    plan = await draft_day(rig)
    assert [phase["phase_id"] for phase in plan["phases"] if phase.get("director_detail")] == [
        "late_morning", "afternoon", "evening", "night",
    ]


@pytest.mark.parametrize("recovery_succeeds", [True, False])
async def test_fallback_gets_one_retry_after_cooldown(rig, recovery_succeeds):
    rig.models.chat.side_effect = TimeoutError()
    original = await draft_day(rig)
    assert original["director_status"] == "fallback"
    rig.time.now = DAY + timedelta(minutes=29)
    assert await draft_day(rig) == original
    rig.models.chat.assert_awaited_once()

    rig.time.now += timedelta(minutes=1)
    if recovery_succeeds:
        rig.models.chat.side_effect = None
        rig.models.chat.return_value = response(phases=[
            candidate("late_morning", "已经开始的时段。"),
            candidate("lunch", "吃过烤鲑鱼，把散开的芝麻拨回饭上。"),
        ])
    updated = await draft_day(rig)
    assert updated["director_status"] == ("drafted" if recovery_succeeds else "fallback")
    assert all(not p.get("director_detail") for p in updated["phases"] if p["start"] <= "09:52")
    rig.time.now += timedelta(hours=1)
    await draft_day(rig)
    assert rig.models.chat.await_count == 2
    if not recovery_succeeds:
        rig.models.chat.side_effect = None
        rig.models.chat.return_value = response(phases=[candidate("night", "把笔盒里散落的纸屑倒掉。")])
        assert (await draft_day(rig, force=True))["director_status"] == "drafted"


async def test_legacy_fallback_recovers_and_claim_covers_full_timeout(rig):
    rig.memory.db.set_meta(f"life:director_attempt:{DAY.date()}", "fallback")
    started = asyncio.Event()
    finish = asyncio.Event()

    async def slow_draft(*args, **kwargs):
        started.set()
        await finish.wait()
        return response(phases=[candidate("night", "窗边的叶尖卷起一个浅浅的角。")])

    rig.models.chat.side_effect = slow_draft
    task = asyncio.create_task(draft_day(rig))
    try:
        await started.wait()
        rig.time.now += timedelta(seconds=55)
        assert (await draft_day(rig, force=True)).get("director_status") != "drafted"
        rig.models.chat.assert_awaited_once()
    finally:
        finish.set()
        plan = await task
    assert plan["director_status"] == "drafted"


async def test_seasonal_seed_ttl_and_outage_are_non_experiential(rig, monkeypatch):
    rig.settings.life_seasonal_search_enabled = True
    research = AsyncMock(return_value={"pages": [{"extract": "东京冬季山茶", "urls": ["https://example.org/camellia"]}]})
    monkeypatch.setattr(web_research, "research", research)
    seed = await seasonal_seed(rig, DAY)
    assert seed["sources"] == ["https://example.org/camellia"] and seed["region"] == "东京世田谷"
    assert await seasonal_seed(rig, DAY + timedelta(hours=1)) == seed
    research.assert_awaited_once()
    assert research.call_args.kwargs["save"] is False
    research.side_effect = TimeoutError()
    assert not await seasonal_seed(rig, DAY + timedelta(hours=19))
    assert not await seasonal_seed(rig, DAY + timedelta(hours=19, minutes=30))
    assert research.await_count == 2
    assert not rig.memory.db.query("SELECT id FROM life_events")


@pytest.mark.parametrize("action", ["pass", "defer", "capture_note", "read_glance", "post_brief"])
async def test_classroom_cost_is_soft_and_selects_only_one_action(rig, monkeypatch, action):
    rig.clock.now = lambda: DAY
    read = AsyncMock(return_value={"ok": True})
    monkeypatch.setattr(learning, "autonomous_read", read)
    event = add_event(rig, "personal_moment", "楼梯拐角那片光只有一指宽。", DAY - timedelta(minutes=10),
                      location="月之森走廊", photo_worthy=True)
    post = AsyncMock(return_value={"ok": True})
    monkeypatch.setattr(rig.moments, "maybe_post_moment", post)

    async def model(slot, messages, **kwargs):
        assert "上课和排练的打断成本高" in messages[0]["content"]
        facts = json.loads(messages[1]["content"])
        assert facts["focus"] == "busy" and facts["minutes_left"] == 38
        assert facts["next_break"]["time"] == at(12).isoformat()
        assert {"pass", "defer", "capture_note", "read_glance", "post_brief"} <= set(facts["options"])
        topic = "为什么在那段琴弦上听见第二个泛音" if action != "pass" else ""
        return response(action=action, topic=topic, event_id=event, reason="考虑到仍在上课。")

    rig.models.chat.side_effect = model
    assert await autonomy.check(rig) == action
    assert (await day_plan(rig, world="", date_text=""))["last_autonomy"] == {
        "action": action, "at": DAY.isoformat(), "reason": "考虑到仍在上课。",
        "status": {"pass": "skipped", "defer": "deferred"}.get(action, "completed"),
        "execution_reason": "",
    }
    assert await autonomy.check(rig) == "等待下次自主检定"
    if action == "defer":
        assert json.loads(rig.memory.db.get_meta("autonomy:default"))["next"] == at(12).timestamp()
    assert read.await_count == int(action == "read_glance")
    if action == "read_glance":
        assert read.call_args.kwargs["glance"] is True
    assert post.await_count == int(action == "post_brief")
    if action == "post_brief":
        assert post.call_args.kwargs == {"kind": "life", "event_id": event, "mode": "brief"}
    assert rig.memory.db.scalar("SELECT COUNT(*) FROM life_events WHERE kind='autonomy_note'") == int(
        action == "capture_note")


@pytest.mark.parametrize("image_status", ["success", "capped", "failed"])
async def test_life_moment_competes_with_reading_and_projects_location(rig, image_status):
    db = rig.memory.db
    event_at = at(8, 47)
    event = add_event(rig, "personal_moment", "擦掉冷窗上的半弧水痕。", event_at,
                      location="公寓", photo_worthy=True)
    note = {"title": "窗上的水汽", "original_text": "温差会让水汽凝结。", "mutsumi_note": "记得这句。",
            "url": "https://example.org/ice", "source": "web_research"}
    db.execute("INSERT INTO companion_readings(world_id,query,at,content) VALUES(?,?,?,?)",
               (rig.memory.world_id, "水汽", (DAY - timedelta(hours=1)).timestamp(), json.dumps(note)))
    assert rig.moments.autonomy_material(DAY)["reading"]["title"] == "窗上的水汽"
    assert rig.moments.get_plan(DAY)["planned_kind"] == "life"
    generate = AsyncMock(return_value={"ok": image_status == "success", "picture_key": "generated"})
    rig.image_gen = SimpleNamespace(usage_today=lambda _: {"canAutoGenerate": image_status != "capped"},
                                    generate=generate)
    rig.models.chat.return_value = response(text="窗上的水痕只擦掉半圈。", event_id=event,
                                           show_location=True, wants_image=True, image_idea="冷窗上的弧形水痕")
    result = await rig.moments.maybe_post_moment(DAY, kind="life", event_id=event, mode="image")
    assert result["ok"]
    post = result["post"]
    assert post["source_kind"] == "life" and post["reading_id"] is None
    assert post["location"] == "月之森教室"
    status = moments_status(rig)
    assert status["sourceStats28Days"] == {"life": 1, "reading": 0}
    assert status["softCooldownMinutes"] == rig.settings.moments_cooldown_hours * 60
    assert status["locationProjection"]["source"] == "live_location"
    assert post["images"] == (["generated"] if image_status == "success" else [])
    assert generate.await_count == int(image_status != "capped")
    if generate.await_count:
        assert generate.call_args.kwargs["scene_context"] == f"公寓（发生时间 {event_at.isoformat()}）"
    assert not rig.moments.life_candidates(DAY)


@pytest.mark.parametrize(("action", "timing"), [
    ("pass", {"next_minutes": 10}),
    ("defer", {"next_check_at": (DAY + timedelta(minutes=10)).isoformat()}),
    ("capture_note", {"next_minutes": 10}),
    ("pass", {}),
])
async def test_expired_contact_ignores_stale_autonomy_and_records_actual_decision(rig, action, timing):
    rig.settings.proactive_enabled = True
    rig._can_deliver = lambda: True
    target = SimpleNamespace(key="private:42", world_id=rig.memory.world_id)
    rig.access = SimpleNamespace(proactive_targets=lambda: [target], proactive_quota=lambda _: 5)
    chain = initialize(rig.memory, target.key, DAY - timedelta(hours=1), 300)
    key = f"autonomy:{rig.memory.world_id}"
    role = rig.memory.role_snapshot(DAY)
    rig.memory.db.set_meta(key, json.dumps({
        "signature": [role.key, 0, [datetime.fromtimestamp(chain["next_at"], rig.clock.tz).isoformat(), [], []]],
        "next": (DAY + timedelta(minutes=45)).timestamp(),
    }))
    reason = "正在忙手边的事。" if timing else "正在比较两样小菜，十分钟后再看。"
    rig.models.chat.return_value = response(action=action, reason=reason, topic="窗边的光", **timing)
    assert await autonomy.check(rig) == action
    # Only structured fields schedule a check. Prose is never parsed as a timer.
    next_at = (DAY + timedelta(minutes=10 if timing else 75)).timestamp()
    saved = snapshot(rig.memory, target.key)
    assert saved["next_at"] == next_at
    assert saved["reason"] == reason and action in saved["last_decision"]
    assert json.loads(rig.memory.db.get_meta(key))["next"] == next_at
    [entry] = rig.memory.store.recent_proactive()
    assert (entry["decision"], entry["note"]) == (action, reason)

    rig.time.now = DAY + timedelta(minutes=9)
    assert await autonomy.check(rig) == "等待下次自主检定"
    rig.time.now += timedelta(minutes=1)
    assert await autonomy.check(rig) == "等待下次自主检定"
    assert saved["next_evaluation_at"] == (DAY + timedelta(minutes=15)).timestamp()
    rig.time.now = DAY + timedelta(minutes=15 if timing else 75)
    assert await autonomy.check(rig) == action
    assert len(rig.memory.store.recent_proactive()) == 2


async def test_followup_wakes_future_chain_and_defer_sets_its_retry_time(rig):
    rig.settings.proactive_enabled = True
    rig._can_deliver = lambda: True
    target = SimpleNamespace(key="private:42", world_id=rig.memory.world_id)
    rig.access = SimpleNamespace(proactive_targets=lambda: [target], proactive_quota=lambda _: 5)
    future = DAY + timedelta(hours=2)
    initialize(rig.memory, target.key, future, 300)
    db = rig.memory.db
    db.execute("INSERT INTO contact_followups(world_id,conversation_id,operation_id,topic,quote,at,created_at)"
               " VALUES(?,?,?,?,?,?,?)", (rig.memory.world_id, target.key, "due", "药吃完了吗", "我一会吃",
                                          DAY.timestamp(), DAY.isoformat()))
    role = rig.memory.role_snapshot(DAY)
    db.set_meta(f"autonomy:{rig.memory.world_id}", json.dumps({
        "signature": [role.key, 0, []], "next": future.timestamp(),
    }))
    rig.models.chat.return_value = response(action="defer", reason="还在上课", next_minutes=10)
    assert await autonomy.check(rig) == "defer"
    assert json.loads(rig.models.chat.await_args.args[1][1]["content"])["contact"]["followups"][0]["topic"] == "药吃完了吗"
    assert snapshot(rig.memory, target.key)["next_at"] == future.timestamp()
    assert db.scalar("SELECT retry_at FROM contact_followups") == (DAY + timedelta(minutes=10)).timestamp()
    assert rig.memory.store.recent_proactive()[0]["decision"] == "defer"
    assert await autonomy.check(rig) == "等待下次自主检定"


@pytest.mark.parametrize("invalid", [TimeoutError(), response(action="not_available"), response()])
async def test_invalid_autonomy_is_distinct_from_model_pass(rig, invalid):
    if isinstance(invalid, Exception):
        rig.models.chat.side_effect = invalid
    else:
        rig.models.chat.return_value = invalid
    assert await autonomy.check(rig) == "decision_failed"
    state = (await day_plan(rig, world="", date_text=""))["last_autonomy"]
    assert state["status"] == "decision_failed" and state["action"] == ""
    assert state["reason"]
    if isinstance(invalid, TimeoutError):
        assert "超时" in state["reason"]


@pytest.mark.parametrize(("status", "expected"), [("failed", "execution_failed"), ("skipped", "execution_skipped")])
async def test_read_decision_keeps_separate_execution_result(rig, monkeypatch, status, expected):
    rig.models.chat.return_value = response(action="read_glance", topic="琴弦泛音", reason="休息时想查一下。")
    monkeypatch.setattr(learning, "autonomous_read", AsyncMock(
        return_value=learning.study_result(status, "测试回执"),
    ))
    assert await autonomy.check(rig) == "read_glance"
    state = (await day_plan(rig, world="", date_text=""))["last_autonomy"]
    assert state["action"] == "read_glance" and state["status"] == expected
    assert state["reason"] == "休息时想查一下。" and state["execution_reason"] == "测试回执"


async def test_post_without_generated_image_reports_text_delivery(rig, monkeypatch):
    event = add_event(rig, "personal_moment", "窗边落了一片叶子。", DAY - timedelta(minutes=2))
    rig.image_gen = SimpleNamespace(usage_today=lambda _: {"canAutoGenerate": True})
    rig.models.chat.return_value = response(action="post_image", event_id=event)
    monkeypatch.setattr(rig.moments, "maybe_post_moment", AsyncMock(
        return_value={"ok": True, "post": {"images": []}},
    ))
    assert await autonomy.check(rig) == "post_image"
    state = (await day_plan(rig, world="", date_text=""))["last_autonomy"]
    assert state["status"] == "execution_partial" and state["execution_reason"] == "配图未生成，已发布文字动态"


@pytest.mark.parametrize(("minutes", "expected"), [(0.5, 0.5), (2, 2), (10, 10), (600, 180)])
def test_next_minutes_respects_bounds(minutes, expected):
    assert autonomy._next_check({"next_minutes": minutes}, DAY, window=at(12), defer=True, busy=True) == (
        DAY + timedelta(minutes=expected)
    )
