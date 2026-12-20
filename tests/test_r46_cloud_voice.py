import base64
import time
from types import SimpleNamespace as N
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from test_companion_multidevice_sync import companion, web_client

from app.asr import ASRService
from app.companion import voice_input
from app.companion.modes import policy
from app.config import Settings
from clients.sync.speech import wav_bytes
from scripts.cloud_gateway import GatewayRuntime

PCM = base64.b64encode(bytes(3200)).decode()


@pytest.mark.parametrize("activity", ["", "standalone", "video", "game"])
async def test_phone_and_desktop_cloud_even_with_local_worker(tmp_path, monkeypatch, activity):
    transcribe = AsyncMock(return_value="好。")
    monkeypatch.setattr(voice_input, "cloud_text", transcribe)
    with companion(tmp_path) as (ctx, link, app):
        ctx.models = N(usage=None)
        ctx.settings.voice_cloud_only = True
        ctx.settings.companion_voice_cloud_fallback = False
        ctx.settings.resource_game_mode = activity == "standalone"
        ctx.settings.game_voice_input = "pause"
        if activity in {"game", "video"}:
            ctx.settings.companion_watch_enabled = True
            ctx.settings.companion_watch_activity = activity
        link.speech.workers["pc"] = (time.monotonic(), True)
        assert policy(ctx.settings)["voiceRoute"] == "cloud"
        async with web_client(app) as client:
            for headers in ({}, {"X-Companion-Desktop": "1"}):
                result = await client.post("/api/clients/voice-input", json={"pcm": PCM}, headers=headers)
                assert result.json() == {"text": "好。", "source": "云端"}
            assert transcribe.await_count == 2 and link.speech.job is None
            assert not link.control.feed()
            transcribe.side_effect = httpx.ReadTimeout("deadline")
            result = await client.post("/api/clients/voice-input", json={"pcm": PCM})
            assert result.status_code == 504 and not link.speech.busy.locked()
            ctx.settings.companion_voice_enabled = False
            result = await client.post("/api/clients/voice-input", json={"pcm": PCM})
            assert result.status_code == 409 and transcribe.await_count == 3


async def test_qq_cloud_only_decoded_record(monkeypatch):
    s = Settings(_env_file=None, voice_cloud_only=True, asr_enabled=False, companion_voice_enabled=True)
    audio = wav_bytes(PCM)
    client = N(call=AsyncMock(return_value={"base64": base64.b64encode(audio + b"trailing").decode()}))
    cloud = AsyncMock(return_value="听到了")
    monkeypatch.setattr(voice_input, "cloud_text", cloud)
    asr = ASRService(s)
    assert not asr.available() and not await asr.preload()
    assert (await asr.transcribe_voice(client, {"file": "qq.silk"})).text == "听到了"
    assert cloud.await_args.args[-1] == audio
    client.call.return_value = {"base64": PCM}
    assert not (await asr.transcribe_voice(client, {"file": "b"})).ok
    s.companion_voice_enabled = False
    assert not (await asr.transcribe_voice(client, {"file": "c"})).ok
    cloud.assert_awaited_once()


async def test_cloud_video_keeps_tts_and_never_starts_asr():
    import asyncio
    gateway = GatewayRuntime.__new__(GatewayRuntime)
    gateway.settings = Settings(_env_file=None)
    gateway._mode_lock, gateway._policy, gateway._asr_preload = asyncio.Lock(), {}, None
    gateway.admin_token, gateway.upstream = "", "http://127.0.0.1"
    gateway.pet = Mock()
    gateway.tts = N(warm_in_background=Mock(), cancel_warmup=AsyncMock(), release_idle=AsyncMock())
    gateway.asr = N(settings=gateway.settings.model_copy(), available=lambda: True,
                    preload=AsyncMock(), release_idle=AsyncMock())
    state = dict(activity="video", gameBudget=False, ready=True, voiceEnabled=True,
                 voiceRoute="cloud", cloudOnly=True, ttsAllowed=True)
    gateway.http = N(get=AsyncMock(return_value=Mock(json=lambda: state.copy())))
    gateway.bulk_http = N(post=AsyncMock(return_value=Mock(json=lambda: {"source": "云端", "text": "好。"})))
    assert (await gateway._transcribe_ptt({"pcm": PCM}))["source"] == "云端"
    gateway.asr.preload.assert_not_called()
    gateway.asr.release_idle.assert_awaited_once_with(force=True)
    gateway.tts.warm_in_background.assert_called_once()
    gateway.tts.release_idle.assert_not_awaited()
    assert gateway.asr.settings.voice_cloud_only


def test_cloud_does_not_use_subscription_key_on_standard_domain():
    s = N(llm_slot=lambda _: N(base_url="https://maas.qianwenaiapi.com/v1", api_key="sk-sp-test"),
          voice_cloud_model="qwen3.8-omni-flash")
    assert not voice_input.cloud_configured(s)
