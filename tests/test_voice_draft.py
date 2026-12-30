import asyncio
import base64
import time
from types import SimpleNamespace as N
from unittest.mock import AsyncMock

import httpx
import pytest
from test_companion_multidevice_sync import companion, web_client

from app.companion import voice_input
from clients.sync.speech import SpeechBridge, wav_bytes

PCM = base64.b64encode(bytes(3200)).decode()
PATH = "/api/clients/voice-input"


async def test_cloud_bridge_only_on_offline_no_implicit_send(tmp_path, monkeypatch):
    cloud = AsyncMock(return_value="云端结果")
    monkeypatch.setattr(voice_input, "cloud_text", cloud)
    with companion(tmp_path) as (ctx, link, app):
        ctx.models = N(usage=None)
        async with web_client(app) as client:
            async def post(**kw):
                return await client.post(PATH, json={"pcm": PCM}, **kw)
            assert (await post(headers={"X-Companion-Desktop": "1"})).status_code == 409
            ctx.settings.companion_voice_cloud_fallback = False
            assert (await post()).status_code == 409
            ctx.settings.companion_voice_cloud_fallback = True
            assert (await post()).json() == {"source": "云端", "text": "云端结果"}
            assert (await client.post(PATH, json={"pcm": "?"})).status_code == 422
            link.speech.workers["pc"] = (time.monotonic(), False)
            assert (await post()).status_code == 409
            link.speech.workers["pc"] = (time.monotonic(), True)
            ctx.settings.resource_game_mode = True
            assert (await post()).status_code == 409
            ctx.settings.game_voice_input = "cloud"
            assert (await post()).json()["source"] == "云端"
            ctx.settings.game_voice_input = "local"
            task = asyncio.create_task(post())
            job = await asyncio.to_thread(link.speech.poll, "pc", {"available": True})
            assert job["release"]
            link.speech.result("pc", {"id": job["id"], "text": "临时识别"})
            assert (await task).json()["source"] == "电脑"
            link.speech.forget()
            assert (await post()).status_code == 409
            link.speech.workers["pc"] = (time.monotonic(), True)
            ctx.settings.resource_game_mode = False
            for text in ["本地结果", ""]:
                task = asyncio.create_task(post())
                job = await asyncio.to_thread(link.speech.poll, "pc", {"available": True})
                assert job["pcm"] == PCM
                assert (await post()).status_code == 409
                assert not link.speech.result("wrong", {"id": job["id"], "text": text})["ok"]
                assert link.speech.result("pc", {"id": job["id"], "text": text})["ok"]
                result = await task
                if text:
                    assert result.json() == {"source": "电脑", "text": text}
                else:
                    assert result.status_code == 422
                assert not link.speech.result("pc", {"id": job["id"], "text": text})["ok"]
            assert cloud.await_count == 2
            assert not link.control.feed()
            assert link.speech.job is None


async def test_cloud_uses_pcm_wav_and_accounts_for_usage(monkeypatch):
    sample = wav_bytes(base64.b64encode(b"\x12\x00\xee\xff" * 800).decode())
    async def call(self, url, **kwargs):
        data = kwargs["json"]["messages"][0]["content"][0]["input_audio"]
        assert data["format"] == "wav"
        assert base64.b64decode(data["data"].split(",")[1]) == sample
        return httpx.Response(200, request=httpx.Request("POST", url), json={
            "usage":{"prompt_tokens": 12, "completion_tokens": 5},
            "choices":[{"message":{"content": '{"transcript":"测试"}'}}]})
    monkeypatch.setattr(httpx.AsyncClient, "post", call)
    monkeypatch.setattr(voice_input, "_connection", lambda *_a, **_kw: N(base_url="https://example.invalid", api_key="test"))
    calls = []
    usage = N(record=lambda name, **kw: calls.append((name, kw["prompt_tokens"])))
    assert await voice_input.cloud_text(N(omni_share_model="test"), usage, wav_bytes(PCM)) == ""
    assert calls == []
    assert await voice_input.cloud_text(N(omni_share_model="test"), usage, sample) == "测试"
    assert calls == [("voice_input", 12)]


def test_invalid_or_late_speech_cannot_be_delivered():
    with pytest.raises(ValueError):
        wav_bytes("AAAA")
    bridge = SpeechBridge()
    bridge.workers["pc"] = (time.monotonic(), True)
    assert bridge.recognize("pc", PCM, timeout=.01) == ""
    assert not bridge.result("pc", {"id": "expired", "text": "late"})["ok"]
    bridge.close()
    assert bridge.route() == (False, None)


async def test_real_pinned_worker_roundtrip_with_long_pcm(tmp_path, monkeypatch):
    from contextlib import suppress
    from urllib.parse import parse_qs, urlsplit

    from app.asr import ASRService
    from clients.sync import speech
    from scripts.local_edge_worker import PinnedClient

    sample = base64.b64encode(bytes(1920000)).decode()
    async def fake_local(asr, encoded):
        assert encoded == sample
        return "已收到完整录音"
    monkeypatch.setattr(speech, "local_text", fake_local)
    monkeypatch.setattr(ASRService, "available", lambda self: True)
    with companion(tmp_path) as (ctx, link, app):
        invite = parse_qs(urlsplit(link.invite("127.0.0.1", role="worker")).query)["invite"][0]
        worker = PinnedClient(f"https://127.0.0.1:{link.port}", link.pin)
        worker.token = (await asyncio.to_thread(worker.post, "/pair", {"invite": invite, "name": "Windows"}))["token"]
        link.approve()
        task = asyncio.create_task(speech.serve_speech(worker, ctx.settings))
        try:
            for _ in range(80):
                if link.speech.route()[1]:
                    break
                await asyncio.sleep(.05)
            assert link.speech.route()[1]
            async with web_client(app) as client:
                result = await asyncio.wait_for(client.post(PATH, json={"pcm":sample}), 12)
                assert result.json() == {"source":"电脑", "text":"已收到完整录音"}
                assert not link.control.feed()
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
