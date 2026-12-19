"""调度重试和离线恢复的集成接缝。"""
from __future__ import annotations

import json
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.admin.api import get_context
from app.admin.config_api import router as config_router
from app.admin.proactive_api import router as proactive_router
from app.companion import autonomy
from app.config import Settings
from app.llm.client import ChatResult
from app.proactive.contact import answered, snapshot
from app.proactive.planner import Decision
from app.qq.client import OneBotNotConnected
from app.restore import restore_stopped
from app.services import build
from clients.sync.host import HostedChannels
from clients.sync.link import Link


async def test_scheduled_delivery_retries_after_failure_and_only_marks_success(tmp_path, monkeypatch):
    ctx = build(Settings(_env_file=None, data_dir=tmp_path, log_level="WARNING", allowed_users=[100]))
    now = datetime(2026, 12, 8, 20, 3, tzinfo=ctx.clock.tz)
    ctx.settings.companion_enabled = False  # 旧定时兼容路径；新版主链另有行为验收。
    ctx.settings.proactive_schedule_enabled = True
    ctx.settings.proactive_schedule_times = "20:00"
    contact = ctx.access.owner()
    ctx.contacts.update(contact.id, proactive_override=1)
    monkeypatch.setattr(ctx.clock, "now", lambda: now)
    calls = []

    async def attempt(**kwargs):
        calls.append(kwargs)
        return SimpleNamespace(sent=len(calls) > 1, text="黄瓜开花了", decision=Decision(True, "test"), blocked_reason="")

    monkeypatch.setattr(ctx.proactive, "run_once", attempt)
    key = f"scheduled_proactive:{now.date()}:20:00"
    await ctx._job_scheduled_proactive()
    assert ctx.memory.db.get_meta(key) is None
    await ctx._job_scheduled_proactive()
    assert ctx.memory.db.get_meta(key) == "1"
    await ctx._job_scheduled_proactive()
    assert len(calls) == 2
    await ctx.llm_client.close()
    ctx.memory.db.close()


async def test_scheduled_pass_does_not_generate_again_each_minute(tmp_path, monkeypatch):
    ctx = build(Settings(_env_file=None, data_dir=tmp_path, log_level="WARNING", allowed_users=[100]))
    now = datetime(2026, 12, 8, 20, 3, tzinfo=ctx.clock.tz)
    ctx.settings.companion_enabled = False  # 旧定时兼容路径；新版主链另有行为验收。
    ctx.settings.proactive_schedule_enabled = True
    ctx.settings.proactive_schedule_times = "20:00"
    contact = ctx.access.owner()
    ctx.contacts.update(contact.id, proactive_override=1)
    monkeypatch.setattr(ctx.clock, "now", lambda: now)
    calls = []

    async def attempt(**kwargs):
        calls.append(kwargs)
        return SimpleNamespace(sent=False, text="", decision=Decision(True, "test"), blocked_reason="模型选择 [PASS]")

    monkeypatch.setattr(ctx.proactive, "run_once", attempt)
    await ctx._job_scheduled_proactive()
    monkeypatch.setattr(ctx.clock, "now", lambda: now.replace(minute=4))
    await ctx._job_scheduled_proactive()
    assert len(calls) == 1
    await ctx.llm_client.close()
    ctx.memory.db.close()


async def test_offline_restore_preserves_new_pending_input_and_safety_snapshot(tmp_path):
    from app.memory.db import Database
    from app.memory.inbox import Inbox
    from app.qq.models import IncomingMessage

    settings = Settings(_env_file=None, data_dir=tmp_path, log_level="WARNING")
    ctx = build(settings)
    ctx.memory.store.add_fact("old fact")
    snapshot = ctx.memory.backup.backup(reason="test")
    ctx.memory.store.add_fact("current fact")
    message = IncomingMessage(99, 100, 0, "private", "恢复期间收到的消息", [], [], "me", 0)
    assert Inbox(ctx.memory.db).receive(message, "default")
    ctx.memory.db.close()
    result = restore_stopped(settings, snapshot)
    assert result["ok"]
    restored = Database(settings.db_path)
    assert restored.scalar("SELECT COUNT(*) FROM facts") == 1
    assert restored.scalar("SELECT COUNT(*) FROM inbox WHERE raw_text=?", (message.text,)) == 1
    assert (settings.backups_dir / result["safetyBackup"]).exists()
    restored.close()
    await ctx.llm_client.close()


async def test_explicit_voice_request_does_not_speak_a_voice_denial(tmp_path):
    from app.llm.output import CharacterReply
    from app.llm.pipeline import DialogPipeline
    from app.memory.db import Database
    from app.qq.models import IncomingMessage

    calls = []
    async def synthesize(*args, **kwargs):
        calls.append(args)
        return SimpleNamespace(ok=True, audio=b"wav")
    pipeline = DialogPipeline.__new__(DialogPipeline)
    pipeline.tts = SimpleNamespace(enabled=True, synthesize=synthesize)
    pipeline.settings = SimpleNamespace(tts_emotion_min_signal=3, tts_cooldown_minutes=10)
    database = Database(tmp_path / "test.db")
    message = IncomingMessage(1, 100, 0, "private", "给我发语音", [], [], "me", 0)
    audio = await pipeline._maybe_voice(CharacterReply(text="我不能发语音。"), message, SimpleNamespace(db=database))
    assert audio == b"" and not calls
    database.close()


@pytest.fixture
async def contact_runtime(tmp_path, monkeypatch):
    ctx = build(Settings(_env_file=None, data_dir=tmp_path, allowed_users=[100], proactive_enabled=True,
                         companion_enabled=True, weather_enabled=False, proactive_cooldown_min=5,
                         qq_channel_enabled=True, client_channel_enabled=True, typing_indicator_enabled=False,
                         llm_chat_api_key="isolated", proactive_bedtime_daily=False))
    now = datetime(2026, 12, 9, 18, 0, tzinfo=ctx.clock.tz)
    time = SimpleNamespace(now=now - timedelta(minutes=1))
    monkeypatch.setattr(ctx.clock, "now", lambda: time.now)
    monkeypatch.setattr(ctx.sender, "_typing_delay", lambda _: 0)
    monkeypatch.setattr(ctx.client, "send_private_msg", AsyncMock(side_effect=OneBotNotConnected("QQ 离线")))
    model = AsyncMock(return_value=ChatResult(text=json.dumps({
        "text": "昨晚折的那只纸船还立在窗边。",
        "contact": {"send": True, "reason": "晚一点想起", "next_at": (now + timedelta(hours=1)).isoformat()},
    }, ensure_ascii=False)))
    monkeypatch.setattr(ctx.models, "chat", model)
    link = Link(tmp_path / "client-pair", tmp_path, host="127.0.0.1", port=0)
    ctx.channels = HostedChannels(ctx, link)
    app = FastAPI()
    app.include_router(proactive_router)
    app.include_router(config_router)
    app.dependency_overrides[get_context] = lambda: ctx
    with TestClient(app) as api:
        try:
            yield ctx, api, model, time, now, link
        finally:
            await ctx.llm_client.close()
            ctx.memory.db.close()


@pytest.mark.parametrize("companion_enabled", [True, False])
async def test_manual_contact_time_saved_by_api_fires_once_with_qq_offline(contact_runtime, companion_enabled):
    ctx, api, model, time, due, link = contact_runtime
    ctx.settings.companion_enabled = companion_enabled
    owner = ctx.access.owner()
    stack = ctx.memory.for_world(owner.world_id)
    key = f"autonomy:{owner.world_id}"
    stack.db.set_meta(key, json.dumps({"next": (due + timedelta(hours=1)).timestamp(), "signature": ["old"]}))

    first = api.put("/api/proactive/contact-time", json={"nextAt": (due + timedelta(minutes=15)).isoformat()})
    assert first.status_code == 200
    body = {"nextAt": due.replace(tzinfo=None).isoformat(timespec="minutes"), "conversationId": owner.key}
    assert api.put("/api/proactive/contact-time", json={**body, "conversationId": "private:999"}).status_code == 400
    result = api.put("/api/proactive/contact-time", json=body)
    assert result.json() == {"ok": True, "nextAt": due.isoformat(), "source": "manual"}
    assert not json.loads(stack.db.get_meta(key))
    answered(stack, owner.key, time.now, 300)
    status = api.get("/api/proactive/status").json()
    assert status["chain"]["source"] == "manual"
    assert status["nextAt"] == due.isoformat()
    assert status["timezone"] == "Asia/Shanghai"
    assert not ctx.client.connected and ctx._can_deliver()

    await ctx._job_contact_schedule()
    assert model.await_count == 0
    time.now = due
    await ctx._job_contact_schedule()
    await ctx._job_contact_schedule()
    assert model.await_count == 1
    assert "后台设定联系" in model.await_args.args[1][0]["content"]
    [entry] = api.get("/api/proactive/log").json()["items"]
    assert (entry["trigger"], entry["decision"]) == ("后台设定联系", "sent")
    assert snapshot(stack, owner.key)["source"] == "natural"
    assert snapshot(stack, owner.key)["next_at"] > due.timestamp()
    assert stack.db.scalar("SELECT COUNT(*) FROM contact_attempts WHERE status='confirmed'") == 1
    assert stack.db.scalar("SELECT COUNT(*) FROM messages WHERE is_proactive=1") == 1
    with link.control.transaction() as db:
        assert [row["status"] for row in db.execute("SELECT status FROM deliveries WHERE channel='app'")] == ["stored"]
    assert any(event["body"].get("text") == entry["text"] for event in link.control.feed())


@pytest.mark.parametrize("speak", [True, False])
async def test_daily_time_from_config_runs_in_companion_mode_without_rechecking(contact_runtime, speak):
    ctx, api, model, time, due, _ = contact_runtime
    owner = ctx.access.owner()
    stack = ctx.memory.for_world(owner.world_id)
    if not speak:
        model.return_value = ChatResult(text=json.dumps({
            "contact": {"send": False, "reason": "正在等炉子关火", "next_at": (due + timedelta(minutes=20)).isoformat()},
        }))
    set_at = api.put("/api/proactive/contact-time", json={"nextAt": (due + timedelta(hours=1)).isoformat()})
    assert set_at.status_code == 200
    assert api.put("/api/config", json={"values": {"proactive_schedule_times": "18:90"}}).status_code == 422
    configured = api.put("/api/config", json={"values": {
        "proactive_schedule_enabled": True, "proactive_schedule_times": "8:00，18:00",
    }})
    assert configured.json()["ok"]
    status = api.get("/api/proactive/status").json()
    assert status["scheduleEnabled"] and status["scheduleTimes"] == "08:00,18:00"

    await ctx._job_contact_schedule()
    assert model.await_count == 0
    time.now = due
    await ctx._job_contact_schedule()
    time.now += timedelta(minutes=1)
    await ctx._job_contact_schedule()
    assert model.await_count == 1
    assert ctx.memory.db.get_meta(f"scheduled_proactive:{due.date()}:18:00") == ("1" if speak else "pass")
    [entry] = stack.store.recent_proactive()
    assert (entry["trigger"], entry["decision"]) == ("定时会话", "sent" if speak else "pass")
    if not speak:
        assert "正在等炉子关火" in entry["note"]
    pending = snapshot(stack, owner.key)
    assert pending["source"] == "manual" and pending["next_at"] == (due + timedelta(hours=1)).timestamp()
    assert stack.store.proactive_sent_today(ctx.clock.day_start_epoch()) == 0


async def test_due_autonomy_contact_updates_chain_and_logs_once(contact_runtime):
    ctx, api, model, time, due, _ = contact_runtime
    owner = ctx.access.owner()
    stack = ctx.memory.for_world(owner.world_id)
    time.now = due
    contact_reply = model.return_value
    model.side_effect = [ChatResult(text='{"action":"contact_brief","reason":"想说一句","topic":"窗边的纸船"}'),
                         contact_reply]
    assert await autonomy.check(ctx) == "contact_brief"
    [entry] = api.get("/api/proactive/log").json()["items"]
    assert entry["decision"] == "sent"
    assert snapshot(stack, owner.key)["next_at"] == (due + timedelta(hours=1)).timestamp()
    assert await autonomy.check(ctx) == "等待下次自主检定"
    assert model.await_count == 2


async def test_game_mode_keeps_due_contact_checks_available(contact_runtime):
    ctx, _, model, time, due, _ = contact_runtime
    owner = ctx.access.owner()
    time.now = due
    ctx.settings.resource_game_mode = True
    model.return_value = ChatResult(text='{"action":"pass","reason":"先陪着他","next_minutes":10}')
    assert await autonomy.check(ctx) == "pass"
    data = json.loads(model.await_args.args[1][1]["content"])
    assert set(data["options"]) == {"pass", "defer", "contact_brief", "contact_full"}
    assert snapshot(ctx.memory, owner.key)["next_at"] == (due + timedelta(minutes=10)).timestamp()


async def test_manual_edit_during_autonomy_does_not_restore_old_cooldown(contact_runtime):
    ctx, api, model, time, due, _ = contact_runtime
    owner = ctx.access.owner()
    stack = ctx.memory.for_world(owner.world_id)
    time.now = due
    revised = due + timedelta(minutes=10)

    async def decide(*args, **kwargs):
        response = api.put("/api/proactive/contact-time", json={"nextAt": revised.isoformat()})
        assert response.status_code == 200
        return ChatResult(text='{"action":"pass","reason":"正在忙","next_minutes":60}')

    model.side_effect = decide
    assert await autonomy.check(ctx) == "pass"
    chain = snapshot(stack, owner.key)
    assert chain["source"] == "manual" and chain["next_at"] == revised.timestamp()
    assert not stack.store.recent_proactive()
    state = json.loads(stack.db.get_meta(f"autonomy:{owner.world_id}"))
    assert not {"lease_until", "next", "signature"} & state.keys()


@pytest.mark.parametrize("scene", ["together", "remote"])
async def test_manual_contact_uses_live_scene_after_waiting(contact_runtime, scene):
    from app.companion.state import update

    ctx, api, model, time, due, link = contact_runtime
    owner = ctx.access.owner()
    stack = ctx.memory.for_world(owner.world_id)
    assert api.put("/api/proactive/contact-time", json={"nextAt": due.isoformat()}).status_code == 200
    time.now = due + timedelta(minutes=25)
    update(stack, {"web_override": {"scene": scene, "location": "公寓",
                                    "until": (time.now + timedelta(hours=1)).isoformat()}},
           source="web", now=time.now)
    assert stack.role_snapshot().scene["scene"] == scene
    ctx.gateway._active.add(object())
    await ctx._job_contact_schedule()
    assert not model.await_count and api.get("/api/proactive/status").json()["contactWaiting"] == "正在处理对话"
    ctx.gateway._active.clear()
    await ctx._job_contact_schedule()
    await ctx._job_contact_schedule()
    assert model.await_count == 1
    prompt = model.await_args.args[1][0]["content"]
    assert ("想开口就当面说" if scene == "together" else "此刻你们隔屏交流") in prompt
    [event] = [e for e in link.control.feed() if e["body"].get("role") == "assistant"]
    assert event["body"]["scene"] == scene
    assert stack.db.scalar("SELECT json_extract(meta_json,'$.scene') FROM messages WHERE is_proactive=1") == scene


async def test_scheduled_contact_recovers_after_missed_window_and_model_error(contact_runtime):
    ctx, api, model, time, due, _ = contact_runtime
    assert api.put("/api/config", json={"values": {
        "proactive_schedule_enabled": True, "proactive_schedule_times": "18:00",
    }}).status_code == 200
    time.now = due + timedelta(minutes=20)
    reply = model.return_value
    model.side_effect = [OSError("模型暂时不可用"), reply]
    key = f"scheduled_proactive:{due.date()}:18:00"
    await ctx._job_contact_schedule()
    assert ctx.memory.db.get_meta(key) is None
    time.now += timedelta(minutes=1)
    await ctx._job_contact_schedule()
    await ctx._job_contact_schedule()
    assert ctx.memory.db.get_meta(key) == "1"
    assert model.await_count == 2
    assert [row["decision"] for row in ctx.memory.store.recent_proactive()] == ["sent", "decision_failed"]


async def test_manual_timeout_releases_lease_and_preserves_retry(contact_runtime, monkeypatch):
    import asyncio

    from app.proactive import contact

    ctx, api, model, time, due, _ = contact_runtime
    owner = ctx.access.owner()
    stack = ctx.memory.for_world(owner.world_id)
    assert api.put("/api/proactive/contact-time", json={"nextAt": due.isoformat()}).status_code == 200
    time.now = due
    monkeypatch.setattr(contact, "CONTACT_TIMEOUT", 0.1)

    async def hang(*_args, **_kwargs):
        await asyncio.Event().wait()

    model.side_effect = hang
    assert "超时" in await ctx._job_contact_schedule()
    chain = snapshot(stack, owner.key)
    assert chain["source"] == "manual" and not chain["lease"]
    assert chain["next_at"] > due.timestamp()
    assert stack.store.recent_proactive()[0]["decision"] == "decision_failed"


async def test_schedule_rolls_over_at_midnight(contact_runtime):
    ctx, api, model, time, due, _ = contact_runtime
    # Use the configured sleep clock only, without a conflicting midnight sleep phase.
    ctx.settings.life_schedule_enabled = False
    ctx.settings.sleep_start = due.replace(hour=1).time()
    time.now = due.replace(hour=0, minute=2) + timedelta(days=1)
    assert api.put("/api/config", json={"values": {
        "proactive_schedule_enabled": True, "proactive_schedule_times": "23:59",
    }}).json()["ok"]
    await ctx._job_contact_schedule()
    assert model.await_count == 1
    assert ctx.memory.db.get_meta(f"scheduled_proactive:{due.date()}:23:59") == "1"
