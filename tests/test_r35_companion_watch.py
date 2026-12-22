"""R35 integration with isolated storage, synthetic frames and injected device I/O."""
import asyncio
import base64
import io
import json
import threading
import time
import wave
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from types import SimpleNamespace as N
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from PIL import Image
from test_companion_multidevice_sync import web_client
from test_pipeline import _message, _pipeline

from app.admin.api import get_context, register_admin_routes
from app.admin.clients_api import router
from app.companion import voice_input
from app.companion.watch import AUDIO_RULE
from app.config import Settings
from app.llm.client import ChatResult
from app.main import capture_epoch
from app.services import build
from clients.sync.capture import CaptureBridge, capability
from clients.sync.host import HostedChannels
from clients.sync.link import Link
from clients.sync.speech import SpeechBridge
from scripts.cloud_gateway import GatewayRuntime, create_gateway_app
from scripts.desktop_capture import LocalCapture
from scripts.ptt_mic import PttController, default_mic, pcm16


def frame(color="green"):
    image = io.BytesIO()
    Image.new("RGB", (48, 48), color).save(image, format="JPEG")
    return image.getvalue()


def audio(sample=b"\x00\x10"):
    data = io.BytesIO()
    with wave.open(data, "wb") as out:
        out.setparams((1, 2, 16000, 0, "NONE", ""))
        out.writeframes(sample * 16000)
    return data.getvalue()


@pytest.fixture
async def ctx(tmp_path):
    settings = Settings(_env_file=None, data_dir=tmp_path, allowed_users=[812345], cloud_brain_mode=True,
                        qq_channel_enabled=False, client_channel_enabled=True, companion_watch_enabled=True,
                        companion_watch_title="第七集", omni_shares_enabled=True, admin_token="")
    ctx = build(settings)
    now = datetime(2026, 12, 14, 14, tzinfo=ctx.clock.tz)
    ctx.clock.now = lambda: now
    ctx.watch.clear()
    link = Link(tmp_path / "pair", tmp_path, "127.0.0.1", 0, cloud_brain_mode=True)
    ctx.channels = HostedChannels(ctx, link)
    ctx.watch.remote_bridge = N(status=Mock(return_value=dict(online=True, screen=True, audio=False)),
                                request=Mock(return_value=frame()), invalidate=Mock(), generation=0)
    ctx.screen.vision = N(describe_bytes=AsyncMock(return_value=N(ok=True, description="吉他手走上舞台")))
    ctx.models.is_available = Mock(return_value=True)
    ctx.models.chat = AsyncMock(return_value=ChatResult('{"should_speak":false,"reason":"静静听"}'))
    ctx.sender._typing_delay = lambda _: 0
    try:
        yield ctx
    finally:
        link.close()
        await ctx.llm_client.close()
        await ctx.memory.stop()


def latest(ctx):
    return ctx.watch.status()["observations"][0]


async def test_static_refresh_retention_and_no_repeated_speech(ctx):
    assert await ctx._job_game_screen() == "已由实时陪伴模式接管"
    assert await ctx._job_companion_watch() == "静静听"
    assert latest(ctx)["decision"] == "quiet"
    assert "等待" in await ctx._job_companion_watch()
    for _ in range(26):
        await ctx.watch.tick(force=True)
    assert ctx.watch.summary()["observationCount"] == 24
    assert latest(ctx)["decision"] == "skipped_unchanged"
    ctx.screen.vision.describe_bytes.assert_awaited_once()
    assert "忽略" in ctx.screen.vision.describe_bytes.await_args.kwargs["prompt"]
    now = ctx.clock.now()
    ctx.clock.now = lambda: now + timedelta(seconds=121)
    await ctx.watch.tick(force=True)
    assert ctx.screen.vision.describe_bytes.await_count == 2
    ctx.models.chat.assert_awaited_once()
    assert ctx.watch.context_block(ctx.clock.now()).count("画面 ·") == 8
    assert not ctx.watch.context_block(now + timedelta(minutes=13))
    assert not ctx.watch.observations(now + timedelta(minutes=23))


async def test_serial_audio_framing_silence_and_repeat(ctx, monkeypatch):
    bridge = ctx.watch.remote_bridge
    bridge.status.return_value["audio"] = True
    bridge.request.side_effect = [frame(), audio(), frame(), audio(), frame(), audio(b"\0\0"),
                                  frame(), ValueError("未授权")]
    perceive = AsyncMock(return_value={"notes": [{"detail": "旁白说，快走"}]})
    monkeypatch.setattr("app.omni_media.perceive", perceive)
    await ctx.watch.tick()
    assert [c.args for c in bridge.request.call_args_list] == [("watch_screen",), ("watch_audio", 8)]
    assert perceive.await_args.kwargs == {"kind": "audio", "focus": AUDIO_RULE}
    assert not perceive.await_args.args[2].exists()
    prompt = ctx.models.chat.await_args.args[1][-1]["content"]
    assert "非用户发言" in prompt and "旁白说" in prompt and AUDIO_RULE in prompt
    for _ in range(3):
        await ctx.watch.tick(force=True)
        assert latest(ctx)["decision"] == "skipped_unchanged"
    ctx.models.chat.assert_awaited_once()
    assert perceive.await_count == 2


@pytest.mark.parametrize("presence", ["remote", "together"])
async def test_delivery_real_dispatch_dedup_and_speech_events(ctx, presence):
    if presence == "together":
        from app.companion.state import update
        now = ctx.clock.now()
        update(ctx.memory, {"scene": presence, "scene_confirmed_at": now.isoformat(), "location": "客厅"},
               source="test", now=now)
    ctx.models.chat.return_value = ChatResult(
        '{"should_speak":true,"reason":"转折","reply_bubbles":["这里换调了。","第二句"],"emotion":"happy"}')
    await ctx.watch.tick()
    assert latest(ctx)["decision"] == "spoke", latest(ctx)
    assert ctx.models.chat.await_args.kwargs == dict(json_mode=True, max_tokens=450, timeout=60)
    row = ctx.memory.db.query_one("SELECT content,meta_json FROM messages WHERE role='assistant'")
    meta = json.loads(row["meta_json"])
    assert row["content"] == "这里换调了。"
    assert meta["source"] == "companion_watch" and meta["scene"] == presence
    prompt = ctx.models.chat.await_args.args[1][0]["content"]
    assert f'scene="{presence}"' in prompt
    assert ("坐在他身旁一起看视频" in prompt) == (presence == "together")
    assert meta["activity"] == "video" and meta["observed_at"] == latest(ctx)["at"]
    assert ctx.watch.summary()["lastSpokeAt"]
    app = application(ctx)
    async with web_client(app) as client:
        page = (await client.get("/api/clients/events?desktop_after=0")).json()
        assert page["watchMode"] and not page["gameMode"]
        assert page["speech"][0]["text"] == row["content"]
        assert page["events"][-1]["body"]["scene"] == presence
    ctx.watch.remote_bridge.request.return_value = frame("white")
    assert "刚说过" in await ctx.watch.tick(force=True)
    ctx.models.chat.assert_awaited_once()
    ctx.watch.remote_bridge.request.return_value = frame("black")
    ctx.screen.vision.describe_bytes.return_value.description = "突然换调"
    assert "说过" in await ctx.watch.tick(force=True)
    assert ctx.models.chat.await_count == 2
    assert ctx.memory.db.scalar("SELECT count(*) FROM messages") == 1


@pytest.mark.parametrize("reason", ["sleep", "dialog", "care", "ticket", "mute"])
async def test_observe_without_interrupting(ctx, monkeypatch, reason):
    if reason == "sleep":
        ctx.clock.moment = lambda: N(is_sleeping=True)
    elif reason == "dialog":
        await ctx._dialog_lock.acquire()
    elif reason == "care":
        monkeypatch.setattr("app.proactive.contact.care_state", lambda *a: (True, ""))
    elif reason == "ticket":
        ctx.coordinator.plan = Mock(return_value=N(valid=lambda: False))
    else:
        ctx.settings.companion_watch_auto_speak = False
    if reason == "sleep":
        assert "暂停采集" in await ctx.watch.tick()
        ctx.watch.remote_bridge.request.assert_not_called()
        ctx.screen.vision.describe_bytes.assert_not_awaited()
        assert not ctx.watch.status()["observations"]
        return
    await ctx.watch.tick()
    assert latest(ctx)["decision"] == ("quiet" if reason == "mute" else "skipped_busy")
    assert latest(ctx)["visual"]
    ctx.models.chat.assert_not_awaited()


async def test_revocation_mid_vision_and_no_overlap(ctx):
    entered, resume = asyncio.Event(), asyncio.Event()

    async def vision(*args, **kwargs):
        entered.set()
        await resume.wait()
        return N(ok=True, description="已过期")

    ctx.screen.vision.describe_bytes = vision
    task = asyncio.create_task(ctx.watch.tick())
    await asyncio.wait_for(entered.wait(), 2)
    assert "尚未完成" in await ctx.watch.tick(force=True)
    ctx.watch.clear()
    resume.set()
    assert await task == "观察已取消"
    assert not ctx.watch.observations(ctx.clock.now())
    ctx.models.chat.assert_not_awaited()


async def test_preflight_drops_interrupted_reply(ctx):
    async def chat(*args, **kwargs):
        ctx.coordinator.foreground()
        return ChatResult('{"should_speak":true,"text":"刚才那一段。"}')
    ctx.models.chat = chat
    await ctx.watch.tick()
    assert latest(ctx)["decision"] == "skipped_busy"
    assert not ctx.channels.link.control.feed()


async def test_periodic_digest_does_not_write_visible_chat(ctx):
    ctx.settings.companion_watch_auto_speak = False
    ctx.watch.remote_bridge.request.side_effect = [frame(c) for c in ("green", "white", "red")]
    for _ in range(3):
        await ctx.watch.tick(force=True)
    now = ctx.clock.now()
    ctx.clock.now = lambda: now + timedelta(minutes=20)
    await ctx.watch.tick()
    await ctx.watch.tick()
    assert ctx.memory.db.scalar("SELECT count(*) FROM episodes WHERE source='companion_watch'") == 1
    assert not ctx.memory.db.scalar("SELECT count(*) FROM messages")


def application(ctx):
    app = FastAPI()
    register_admin_routes(app)
    app.include_router(router)
    app.dependency_overrides[get_context] = lambda: ctx
    return app


async def test_admin_controls_and_disable_digest(ctx):
    async with web_client(application(ctx)) as client:
        url = "/api/watch/"
        data = (await client.get(url + "status")).json()
        assert data["capture"]["online"] and "voice" in data
        for bad in ({"title": "长" * 121}, {"enabled": "no"}, {"activity": "other"}, {"mic": True}):
            assert (await client.put(url + "config", json=bad)).status_code == 422
        response = await client.put(url + "config", json=dict(activity="game", sample_interval_seconds=1,
                                    audio_seconds=180, auto_speak=False, min_speak_gap_seconds=2000))
        cfg = response.json()["config"]
        assert cfg["sample_interval_seconds"] == 15 and cfg["audio_seconds"] == 15
        assert cfg["min_speak_gap_seconds"] == 600 and not cfg["auto_speak"]
        assert ctx.config_store.load()["companion_watch_activity"] == "game"
        assert (await client.post(url + "tick")).json()["result"] == "静音观察模式"
        assert ctx.watch._frame
        assert not (await client.put(url + "config", json={"enabled": False})).json()["enabled"]
        assert not ctx.watch._frame
        assert "一起玩游戏" in ctx.memory.db.scalar("SELECT title FROM episodes WHERE source='companion_watch'")
        assert not (await client.post(url + "clear")).json()["observations"]
        assert not (await client.post(url + "tick")).json()["status"]["observationCount"]


@pytest.mark.parametrize(("kind", "cap"), [("watch_screen", "screen"), ("watch_audio", "audio")])
async def test_scoped_bridge_and_control_epochs(ctx, kind, cap):
    link = ctx.channels.link
    bridge = CaptureBridge()
    bridge.policy = lambda key: capture_epoch(ctx, link, key)
    assert capability(kind) == cap
    assert not ctx.settings.resource_game_mode and not ctx.settings.media_listen_enabled
    bridge.poll("pc", {cap: True}, wait=0)
    raw = frame() if cap == "screen" else audio()
    with ThreadPoolExecutor(1) as pool:
        task = pool.submit(bridge.request, kind, 8)
        job = bridge.poll("pc", {cap: True}, 2)["job"]
        assert job["kind"] == kind
        assert bridge.result("pc", {"id": job["id"], "data": base64.b64encode(raw).decode()})["accepted"]
        assert task.result(timeout=2) == raw
    ctx.settings.companion_watch_audio_enabled = False
    assert (bridge.policy(kind) is None) == (cap == "audio")
    ctx.settings.companion_watch_audio_enabled = True
    ctx.settings.companion_watch_enabled = False
    assert bridge.policy(kind) is None
    ctx.settings.companion_watch_enabled = True
    ctx._stopping = True
    assert bridge.policy(kind) is None
    ctx._stopping = False
    for owner, phase in (("phone", "ready"), ("pc", "sync")):
        link.control.status = Mock(return_value=dict(owner=owner, phase=phase, epoch=3))
        assert bridge.policy(kind) is None


def test_desktop_grant_and_lock(tmp_path, monkeypatch):
    device = LocalCapture(tmp_path / "caps.json")
    grab = Mock(return_value=frame())
    monkeypatch.setattr("scripts.desktop_capture.capture_selected", grab)
    monkeypatch.setattr("scripts.desktop_capture.desktop_unlocked", lambda: True)
    for kind in ("watch_screen", "watch_audio"):
        with pytest.raises(ValueError):
            device.collect({"kind": kind})
        device.configure(capability(kind), True)
    assert base64.b64decode(device.collect({"kind": "watch_screen"})) == frame()
    monkeypatch.setattr("scripts.desktop_capture.desktop_unlocked", lambda: False)
    for kind in ("watch_screen", "watch_audio"):
        with pytest.raises(ValueError):
            device.collect({"kind": kind})
    grab.assert_called_once()


async def test_local_consent_and_internal_asr(ctx, monkeypatch):
    ctx.settings.cloud_brain_mode = False
    caps = dict(online=True, screen=False, audio=False)
    ctx.watch._local_ready = lambda: caps
    ctx.screen._capture = Mock(return_value=frame())

    def loopback(seconds, *, data_dir, allowed):
        assert allowed() and seconds == 8
        path = data_dir / "wave.wav"
        path.write_bytes(audio())
        return path

    record = Mock(side_effect=loopback)
    monkeypatch.setattr("app.companion.watch.capture_loopback", record)
    ctx.audio_tags = N(describe=AsyncMock(return_value="音乐"))
    ctx.asr = N(available=lambda: True, transcribe=AsyncMock(return_value=N(ok=True, text="你好")))
    await ctx.watch.tick()
    record.assert_not_called()
    ctx.screen._capture.assert_not_called()
    caps.update(screen=True, audio=True)
    await ctx.watch.tick(force=True)
    assert "作品台词" in latest(ctx)["internal_audio"]
    ctx.screen._capture.assert_called_once()
    ctx.watch.remote_bridge.request.assert_not_called()


async def test_client_batch_and_pipeline_framing(ctx, tmp_path):
    await ctx.watch.tick()
    async with web_client(application(ctx)) as client:
        for source in (None, "companion_ptt"):
            body = dict(id=str(uuid4()), scene="together", text="刚才呢", at=int(time.time()))
            if source:
                body.update(source=source)
            assert (await client.post("/api/clients/input", json=body)).status_code == 200
    ctx.channels.handle = AsyncMock()
    for expected in ("companion", "companion_ptt"):
        batch = ctx.channels.link.control.claim_batch()
        assert len(batch) == 1
        await ctx.channels.process_batch(batch)
        msg = ctx.channels.handle.await_args.args[0]
        assert msg.companion_meta["source"] == expected
    pipe, models, _ = _pipeline(tmp_path, ['{"text":"看到了。"}'])
    pipe.watch = ctx.watch
    pipe.clock.now = ctx.clock.now
    message = _message("刚才呢")
    message.companion_meta.update(msg.companion_meta)
    await pipe.handle(message)
    prompt = models.calls[0][0]["content"]
    assert "实时陪伴观察（一起看/玩）" in prompt and "外部麦克风按键开麦" in prompt
    assert "吉他手" in prompt and "内部声音" in prompt
    await pipe.drain()


async def test_cancelled_worker_owns_lock_through_job_cleanup(monkeypatch):
    bridge = SpeechBridge()
    bridge.workers["pc"] = (time.monotonic(), True)
    ctx = N(settings=N(companion_voice_enabled=True, client_channel_enabled=True, resource_game_mode=False))
    link = N(control=N(status=lambda: dict(owner="pc", phase="ready")), speech=bridge)
    pcm = base64.b64encode(bytes(16000)).decode()
    original = bridge.cancel
    signal = threading.Event()

    def delayed_cancel(event):
        signal.set()  # Deliberately keep the worker waiting until the assertions complete.

    monkeypatch.setattr(bridge, "cancel", delayed_cancel)
    task = asyncio.create_task(voice_input.transcribe(ctx, link, pcm))
    job = await asyncio.to_thread(bridge.poll, "pc", {"available": True})
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    try:
        assert signal.is_set() and bridge.busy.locked() and bridge.job["id"] == job["id"]
        with pytest.raises(HTTPException, match="上一条"):
            await voice_input.transcribe(ctx, link, pcm)
    finally:
        original(bridge.job["cancelled"])
    assert await asyncio.to_thread(bridge.busy.acquire, True, 2)
    assert bridge.job is None
    bridge.busy.release()
    assert not bridge.result("pc", {"id": job["id"], "text": "过期"})["ok"]
    again = asyncio.create_task(voice_input.transcribe(ctx, link, pcm))
    job = await asyncio.to_thread(bridge.poll, "pc", {"available": True})
    assert bridge.result("pc", {"id": job["id"], "text": "下一次"})["ok"]
    assert (await again)["text"] == "下一次"
    assert not bridge.busy.locked()


@pytest.fixture
def mic(tmp_path):
    flags = N(down=False, unlocked=True, now=0.0, raw=b"\x00\x10" * 16000)
    recorder = N(start=Mock(), stop=Mock(side_effect=lambda: asyncio.sleep(0, result=(flags.raw, 16000, 1))))
    device = PttController(tmp_path / "local-ptt.json", key_poller=Mock(side_effect=lambda key: flags.down),
                           recorder=recorder, unlocked=lambda: flags.unlocked, clock=lambda: flags.now,
                           transcriber=AsyncMock(return_value=dict(text="刚才那一段", source="电脑")),
                           submitter=AsyncMock())
    return device, flags


async def test_hold_disabled_and_auto_send(mic):
    device, flags = mic
    device.poll()
    device.key_poller.assert_not_called()
    with pytest.raises(ValueError):
        device.toggle()
    device.recorder.start.assert_not_called()
    device.configure({"enabled": True})
    flags.down = True
    device.poll()
    device.poll()
    device.recorder.start.assert_called_once()
    assert device.state == "recording"
    flags.down = False
    flags.now = 1
    device.poll()
    device.recorder.stop.assert_called_once()
    assert device.state == "transcribing"
    await device._task
    assert device.state == "idle" and device.status()["lastSource"] == "电脑"
    body = device.submitter.await_args.args[0]
    assert body["scene"] == "auto" and body["source"] == "companion_ptt"
    assert base64.b64decode(device.transcriber.await_args.args[0]["pcm"]) == flags.raw
    assert json.loads(device.path.read_text()) == device.config.model_dump()


@pytest.mark.parametrize("case", ["toggle", "cap", "lock", "disable", "silent", "tap", "failure"])
async def test_ptt_stop_conditions_and_recovery(mic, case):
    device, flags = mic
    device.configure({"enabled": True, "mode": "toggle" if case == "toggle" else "hold", "auto_send": False})
    flags.down = True
    device.poll()
    flags.now = 1
    if case == "toggle":
        flags.down = False
        device.poll()
        assert device.state == "recording"
        flags.down = True
    elif case == "cap":
        flags.now = 60
    elif case == "lock":
        flags.unlocked = False
    elif case == "disable":
        device.configure({"enabled": False})
    else:
        flags.down = False
        if case == "tap":
            flags.now = 0.1
        if case == "silent":
            flags.raw = bytes(32000)
        if case == "failure":
            device.transcriber.side_effect = RuntimeError()
    device.poll()
    await device._task
    assert device.state == ("error" if case == "failure" else "idle")
    if case == "failure":
        device.transcriber.side_effect = None
        device.toggle()
        flags.now += 1
        device.toggle()
        await device._task
        assert device.state == "idle"
    if case in ("toggle", "cap"):
        assert device.status()["lastTranscript"]
        device.poll()
        device.recorder.start.assert_called_once()
    elif case != "failure":
        device.transcriber.assert_not_awaited()
    device.submitter.assert_not_awaited()


async def test_no_implicit_restart_on_unlock_and_clean_shutdown(mic):
    device, flags = mic
    flags.down = True
    device.configure({"enabled": True})
    device.poll()
    device.recorder.start.assert_not_called()
    flags.down = False
    device.poll()
    flags.down = True
    device.poll()
    assert device.state == "recording"
    flags.unlocked = False
    device.poll()
    await device._task
    flags.unlocked = True
    device.poll()
    device.recorder.start.assert_called_once()
    device.toggle()
    await device.stop()
    assert device.state == "idle"
    assert device.recorder.stop.call_count == 2
    device.transcriber.assert_not_awaited()


async def test_no_send_after_disabling_during_transcription(mic):
    device, flags = mic
    device.configure({"enabled": True})
    started, finish = asyncio.Event(), asyncio.Event()

    async def delayed(body):
        started.set()
        await finish.wait()
        return {"text": "已取消"}

    device.transcriber = delayed
    device.toggle()
    flags.now = 1
    device.toggle()
    await asyncio.wait_for(started.wait(), 3)
    device.configure({"enabled": False})
    finish.set()
    await device._task
    assert not device.status()["lastTranscript"]
    device.submitter.assert_not_awaited()


def test_pcm_and_loopback_denial():
    assert len(pcm16(b"\x00\x10" * 96000, 48000, 2)) == 32000
    assert len(pcm16(b"\x00\x10" * (61 * 16000), 16000, 1)) == 60 * 32000
    for info in ({"isLoopbackDevice": True}, {}, {"isLoopbackDevice": False, "name": "Stereo Mix"}):
        with pytest.raises(ValueError):
            default_mic(N(get_default_input_device_info=Mock(return_value={"maxInputChannels": 1, **info})))


async def test_watch_only_cloud_pet_speech_without_game_budget(monkeypatch):
    pet = N(process=N(pid=7, poll=lambda: None), command=Mock(), set_game_mode=Mock())
    runtime = N(pet=pet, _stopping=False, upstream="http://localhost", admin_token="")
    pages = [
        {"events": [], "speech": [], "gameMode": False, "watchMode": True},
        {"events": [], "speech": [{"seq": 1, "text": "看到了。"}], "gameMode": False, "watchMode": True},
    ]

    async def get(*args, **kwargs):
        page = pages.pop(0)
        runtime._stopping = not pages
        return httpx.Response(200, json=page, request=httpx.Request("GET", runtime.upstream))

    runtime.http = N(get=get)
    monkeypatch.setattr("scripts.cloud_gateway.asyncio.sleep", AsyncMock())
    await GatewayRuntime._watch_cloud_replies(runtime)
    pet.command.assert_called_once_with("speech", text="看到了。", watch=True)
    pet.set_game_mode.assert_called_with(False)


async def test_gateway_local_ptt_and_status(mic):
    device, flags = mic
    runtime = N(settings=N(onebot_reverse_path="/ws"), ptt=device, ptt_status=device.status, upstream="http://localhost", admin_token="",
                http=N(request=AsyncMock(return_value=httpx.Response(200, json={}))), tts=N(status=dict),
                capture=N(status=dict), outbox=N(status=dict))
    app = create_gateway_app(runtime)
    url = "/api/desktop/ptt"
    async with web_client(app) as client:
        assert not (await client.get(url)).json()["enabled"]
        assert (await client.post(url + "/toggle", json={})).status_code == 409
        assert (await client.put(url, json={"hotkey": "F1"})).status_code == 422
        assert (await client.put(url, json={"enabled": True}, headers={"Origin": "https://example.invalid"})).status_code == 403
        assert (await client.put(url, json={"enabled": True})).json()["enabled"]
        assert (await client.post(url + "/toggle", json={})).json()["state"] == "recording"
        assert (await client.get("/api/status")).json()["localPtt"]["state"] == "recording"
        flags.now = 1
        await client.post(url + "/toggle", json={})
        await device._task
        device.submitter.assert_awaited_once()
    runtime.bulk_http = N(post=AsyncMock(return_value=httpx.Response(
        200, request=httpx.Request("POST", "http://localhost"), json={"text": "转写"})))
    assert (await GatewayRuntime._transcribe_ptt(runtime, {"pcm": "sample"}))["text"] == "转写"
    call = runtime.bulk_http.post.await_args
    assert call.args[0].endswith("/api/clients/voice-input")
    assert call.kwargs["headers"]["X-Companion-Desktop"] == "1" and "X-Admin-Token" in call.kwargs["headers"]
