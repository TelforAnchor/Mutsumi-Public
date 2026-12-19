import base64
import io
import wave
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from PIL import Image

from app.media_listen import MediaListener, invited_to_listen
from app.screen import ScreenWatcher
from clients.sync.capture import CaptureBridge, validate_sample
from clients.sync.link import Link
from scripts.desktop_capture import LocalCapture, encode_output
from scripts.local_edge_worker import PinnedClient, WorkerHTTPError


def jpeg():
    buf = io.BytesIO()
    Image.new("RGB", (48, 48), "teal").save(buf, format="JPEG")
    return buf.getvalue()


def test_paired_transport_one_shot(tmp_path):
    link = Link(tmp_path / "pair", tmp_path, "127.0.0.1", 0, cloud_brain_mode=True)
    try:
        def pair(role):
            worker = PinnedClient.pair(link.invite("127.0.0.1", role=role), role)
            link.approve()
            return worker

        phone = pair("client")
        with pytest.raises(WorkerHTTPError) as denied:
            phone.post("/worker/capture/result", {})
        assert denied.value.status == 403
        worker = pair("worker")
        bridge = link.capture
        bridge.policy = lambda k: 2
        with pytest.raises(ValueError, match="离线"):
            bridge.request("screen")
        with ThreadPoolExecutor(2) as pool:
            poll = pool.submit(worker.post, "/worker/capture/poll", {"screen": True})
            with bridge.condition:
                assert bridge.condition.wait_for(lambda: bridge.status()["screen"], 2)
            wanted = pool.submit(bridge.request, "screen")
            job = poll.result(4)["job"]
            assert not link.worker_online()
            receipt = {"id": job["id"], "data": base64.b64encode(jpeg()).decode()}
            assert not bridge.result("different-worker", receipt)["accepted"]
            assert worker.post("/worker/capture/result", receipt)["accepted"]
            assert wanted.result(3) == jpeg()
            assert not worker.post("/worker/capture/result", receipt)["accepted"]
    finally:
        link.close()


def test_disabled_while_pending():
    bridge = CaptureBridge()
    bridge.policy = lambda k: 1
    bridge.poll("pc", {"screen": True}, 0)
    with ThreadPoolExecutor(1) as pool:
        pending = pool.submit(bridge.request, "game")
        job = bridge.poll("pc", {"screen": True}, 1)["job"]
        bridge.invalidate()
        with pytest.raises(ValueError, match="设置已改变"):
            pending.result(1)
        assert not bridge.result("pc", {"id": job["id"], "data": "x"})["accepted"]


def test_local_default_deny_and_locked(tmp_path, monkeypatch):
    cfg = tmp_path / "capture.json"
    edge = LocalCapture(cfg)
    job = {"kind": "screen"}
    capture = Mock(return_value=jpeg())
    monkeypatch.setattr("app.screen.capture_jpeg", capture)
    monkeypatch.setattr("scripts.desktop_capture.desktop_unlocked", lambda: True)
    with pytest.raises(ValueError):
        edge.collect(job)
    edge.configure("screen", True)
    assert base64.b64decode(LocalCapture(cfg).collect(job)) == jpeg()
    monkeypatch.setattr("scripts.desktop_capture.desktop_unlocked", lambda: False)
    with pytest.raises(ValueError):
        edge.collect(job)
    capture.assert_called_once()


async def test_cloud_screen_never_uses_server_desktop_and_skips_static_frame():
    settings = SimpleNamespace(cloud_brain_mode=True, resource_game_mode=True,
                               screen_watch_enabled=True, screen_capture_enabled=True)
    forbidden = Mock(side_effect=AssertionError)
    vision = SimpleNamespace(describe_bytes=AsyncMock(return_value=SimpleNamespace(ok=True, description="测试画面")))
    screen = ScreenWatcher(None, settings, vision, capture=forbidden, foreground=forbidden)
    assert not (await screen.look())["seen"]
    screen.remote_bridge = SimpleNamespace(generation=0, request=Mock(return_value=jpeg()))
    assert (await screen.look(game=True))["seen"]
    assert not (await screen.look(game=True))["seen"]
    vision.describe_bytes.assert_awaited_once()
    forbidden.assert_not_called()


async def test_invited_cloud_loopback_and_temp_cleanup(tmp_path, monkeypatch):
    pcm = tmp_path / "fixture.wav"
    with wave.open(str(pcm), "wb") as w:
        w.setparams((2, 2, 48000, 0, "NONE", ""))
        w.writeframes(b"\x80\x10" * 96000)
    raw = encode_output(pcm)
    validate_sample("audio", raw, 3)
    settings = SimpleNamespace(cloud_brain_mode=True, media_invited_enabled=True, omni_shares_enabled=True)
    listen = MediaListener(settings, tmp_path)
    listen.remote_bridge = SimpleNamespace(generation=0, request=Mock(return_value=raw))
    model = AsyncMock(return_value={"duration": 1, "notes": [{"detail": "测试声音"}]})
    monkeypatch.setattr("app.omni_media.perceive", model)
    assert await listen.observe() == ""
    assert "测试声音" in await listen.listen_once()
    assert not model.await_args.args[2].exists()
    listen.remote_bridge.request.side_effect = ValueError("接口离线")
    assert "离线" in await listen.listen_once()
    assert model.await_count == 1
    assert invited_to_listen("来听听我的电脑在播什么")
    assert not invited_to_listen("不要听我的电脑")
    assert not invited_to_listen("我昨天听了一首歌")
