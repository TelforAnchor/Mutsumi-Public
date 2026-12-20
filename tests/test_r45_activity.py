import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, MagicMock, Mock

import httpx
import pytest

from app.companion.modes import policy
from app.config import Settings
from scripts.cloud_gateway import GatewayRuntime
from scripts.ptt_mic import PttController


def test_watch_overrides_and_restores_standalone():
    s = Settings(_env_file=None, resource_game_mode=True, game_voice_input="local",
                 companion_watch_enabled=True, companion_watch_activity="video",
                 tts_enabled=True, cloud_brain_mode=False)
    assert policy(s)["ttsAllowed"] and policy(s)["voiceRoute"] == "auto"
    s.companion_watch_activity = "game"
    assert not policy(s)["ttsAllowed"] and policy(s)["voiceRoute"] == "cloud"
    s.companion_watch_enabled = False
    assert policy(s)["gameBudget"] and policy(s)["voiceRoute"] == "local"


@pytest.mark.asyncio
async def test_video_to_game_releases_models_and_reroutes(monkeypatch):
    gateway = GatewayRuntime.__new__(GatewayRuntime)
    gateway.settings = Settings(_env_file=None)
    gateway._mode_lock, gateway._policy, gateway._asr_preload = asyncio.Lock(), {}, None
    gateway.admin_token, gateway.upstream = "", "http://127.0.0.1"
    gateway.pet = Mock()
    gateway.tts = NS(warm_in_background=Mock(), cancel_warmup=AsyncMock(), release_idle=AsyncMock())
    gateway.asr = NS(settings=gateway.settings.model_copy(), available=lambda: True,
                     preload=AsyncMock(), release_idle=AsyncMock())
    state = dict(activity="video", gameBudget=False, ready=True, voiceEnabled=True,
                 voiceRoute="auto", ttsAllowed=True)
    get = AsyncMock(return_value=Mock(json=lambda: state.copy()))
    post = AsyncMock(return_value=Mock(json=lambda: {"text": "测试", "source": "云端"}))
    gateway.http, gateway.bulk_http = NS(get=get), NS(post=post)
    local = AsyncMock(return_value="你好")
    monkeypatch.setattr("clients.sync.speech.local_text", local)
    assert (await gateway._transcribe_ptt({"pcm": "x"}))["source"] == "电脑"
    await asyncio.sleep(0)
    gateway.asr.preload.assert_awaited_once()
    gateway.tts.warm_in_background.assert_called_once()
    post.assert_not_awaited()
    state.update(activity="game", gameBudget=True, voiceRoute="cloud", ttsAllowed=False)
    assert (await gateway._transcribe_ptt({"pcm": "y"}))["source"] == "云端"
    gateway.asr.release_idle.assert_awaited_once_with(force=True)
    gateway.tts.release_idle.assert_awaited_once_with(force=True)
    gateway.pet.set_game_mode.assert_called_with(True)
    local.assert_awaited_once()
    post.assert_awaited_once()


@pytest.mark.asyncio
async def test_ptt_reports_server_error_and_keeps_previous_success(tmp_path):
    req = httpx.Request("POST", "https://example.invalid/")
    resp = httpx.Response(502, json={"detail": "云端转写返回 HTTP 429"}, request=req)
    submit = AsyncMock()
    ptt = PttController(tmp_path / "ptt.json", unlocked=lambda: True, submitter=submit,
                        transcriber=AsyncMock(side_effect=httpx.HTTPStatusError("bad", request=req, response=resp)))
    ptt.configure({"enabled": True, "auto_send": True})
    ptt.transcript = "上一条"
    pending = asyncio.sleep(0, result=(b"\x00\x12" * 8000, 16000, 1))
    await ptt._finish(pending, ptt._revision, False)
    assert "429" in ptt.last_error and ptt.transcript == "上一条"
    submit.assert_not_awaited()


def test_capture_negative_origin_region_only(monkeypatch):
    from PIL import ImageGrab

    from app.screen import _grab_region
    capture = MagicMock()
    capture.__enter__.return_value.grab.return_value = NS(size=(2, 2), raw=bytearray([1, 2, 3, 0] * 4))
    monkeypatch.setitem(sys.modules, "mss", NS(mss=lambda: capture))
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(ImageGrab, "grab", Mock(side_effect=AssertionError("unexpected full capture")))
    box = (-2, 0, 0, 2)
    assert _grab_region(box).getpixel((0, 0)) == (3, 2, 1)
    capture.__enter__.return_value.grab.assert_called_once_with(box)


def test_android_moment_bounds_and_retry():
    source = Path("clients/android/CompanionActivity.java").read_text(encoding="utf8")
    assert "image.uploadedKey == null" in source and "peer.uploadPicture(momentPayload(image.uri))" in source
    assert "catch (Peer.SizeLimitException" in source and "decodePhoto(uri, 2560)" in source
    assert "out.size() <= limit" in source and "Peer.read(stream, 8 * 1024 * 1024)" not in source
