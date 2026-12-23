"""A blocked playback device must not take the screen bridge offline."""
import subprocess
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from app.media_listen import _wait_audio
from scripts.cloud_gateway import create_gateway_app
from scripts.desktop_capture import LocalCapture


@pytest.mark.parametrize("cancel", [True, False])
def test_stuck_audio_terminated(monkeypatch, cancel):
    proc = Mock()
    proc.poll.return_value = None
    proc.wait.side_effect = [0] if cancel else [subprocess.TimeoutExpired("audio", 1), 0]
    monkeypatch.setattr("app.media_listen.time", SimpleNamespace(monotonic=iter([1, 5]).__next__))
    assert not _wait_audio(proc, 4, lambda: not cancel)
    proc.kill.assert_called_once()
    proc.wait.assert_called_with(timeout=2)


def test_audio_backoff_keeps_screen(tmp_path, monkeypatch):
    edge = LocalCapture(tmp_path / "permissions.json")
    edge.configure("screen", True)
    edge.configure("audio", True)
    monkeypatch.setattr("scripts.desktop_capture.desktop_unlocked", lambda: True)
    monkeypatch.setattr("scripts.desktop_capture.capture_selected", lambda _: b"fresh")
    monkeypatch.setattr("app.companion.watch_audio.playing", lambda: False)
    clock = SimpleNamespace(monotonic=Mock(return_value=100))
    monkeypatch.setattr("scripts.desktop_capture.time", clock)

    def blocked(*args, **kwargs):
        clock.monotonic.return_value += 9
    record = Mock(side_effect=blocked)
    monkeypatch.setattr("app.media_listen.capture_loopback", record)
    for i in range(2):
        with pytest.raises(ValueError):
            edge.collect({"kind": "watch_audio", "seconds": 4})
        assert edge.collect({"kind": "watch_screen"}) == "ZnJlc2g="
    record.assert_called_once()
    assert edge.status()["audioRetrySeconds"] == 60
    clock.monotonic.return_value += 61
    with pytest.raises(ValueError):
        edge.collect({"kind": "watch_audio", "seconds": 4})
    assert record.call_count == 2


def test_preview_local_only(tmp_path, monkeypatch):
    edge = LocalCapture(tmp_path / "permissions.json")
    runtime = SimpleNamespace(capture=edge, settings=SimpleNamespace(onebot_reverse_path="/ws/onebot"))
    client = TestClient(create_gateway_app(runtime), client=("127.0.0.1", 4321), base_url="http://127.0.0.1")
    capture = Mock(return_value=b"jpeg")
    monkeypatch.setattr("scripts.desktop_capture.capture_selected", capture)
    monkeypatch.setattr("scripts.desktop_capture.desktop_unlocked", lambda: True)
    path, body = "/api/desktop/capture-preview", {"target": "primary"}
    assert client.post(path, json=body).status_code == 409
    edge.configure("screen", True)
    assert client.post(path, json=body, headers={"Origin": "https://example.org"}).status_code == 403
    assert client.post(path, json={"target": "foreground"}).status_code == 409
    capture.assert_not_called()
    result = client.post(path, json=body)
    assert result.content == b"jpeg" and result.headers["cache-control"] == "no-store"
    monkeypatch.setattr("scripts.desktop_capture.desktop_unlocked", lambda: False)
    assert client.post(path, json=body).status_code == 409
    capture.assert_called_once_with("primary")
