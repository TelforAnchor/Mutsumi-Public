"""资源释放与取消必须真的回收子进程，不能只改状态栏。"""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.asr import ASRService
from app.audio_tags import AudioTagger
from app.core.processes import reap_process
from app.memory.db import Database
from app.tts import TTSService


class Process:
    pid = 123

    def __init__(self, *, exits: bool = True) -> None:
        self.returncode = None
        self.exits = exits
        self.terminated = False
        self.killed = False
        self.waited = False

    def terminate(self):
        self.terminated = True
        if self.exits:
            self.returncode = 0

    def kill(self):
        self.killed = True
        self.returncode = -9

    async def wait(self):
        self.waited = True
        while self.returncode is None:
            await asyncio.sleep(0.001)
        return self.returncode


async def test_stubborn_process_is_killed_and_reaped():
    process = Process(exits=False)
    await reap_process(process, timeout=0.002)
    assert process.terminated and process.killed and process.waited


async def test_audio_cancel_reaps_worker(monkeypatch):
    process = Process()
    entered = asyncio.Event()

    async def communicate(_input):
        entered.set()
        await asyncio.Future()

    process.communicate = communicate

    async def spawn(*_args, **_kwargs):
        return process

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    tagger = AudioTagger(SimpleNamespace(audio_tags_enabled=True, audio_tag_timeout_seconds=30))
    monkeypatch.setattr(tagger, "available", lambda: True)
    task = asyncio.create_task(tagger.labels(Path("audio.wav")))
    await entered.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert process.terminated and process.waited
    assert tagger.status()["pid"] is None


async def test_audio_requests_never_load_two_models(monkeypatch):
    active = 0
    peak = 0

    async def spawn(*_args, **_kwargs):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        process = Process()

        async def communicate(_input):
            nonlocal active
            await asyncio.sleep(0.005)
            active -= 1
            process.returncode = 0
            return json.dumps({"labels": [{"label": "Music", "score": 0.9}]}).encode(), b""

        process.communicate = communicate
        return process

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    tagger = AudioTagger(SimpleNamespace(audio_tags_enabled=True))
    monkeypatch.setattr(tagger, "available", lambda: True)
    results = await asyncio.gather(*(tagger.labels(Path("x.wav")) for _ in range(3)))
    assert peak == 1
    assert all(result[0]["label"] == "Music" for result in results)


async def test_asr_idle_release_respects_running_work():
    service = ASRService(SimpleNamespace(asr_enabled=True, asr_idle_minutes=1))
    process = Process()
    service._proc = process
    service._last_used = time.monotonic() - 120
    async with service._lock:
        assert not await service.release_idle(force=True)
        assert not process.terminated
    assert await service.release_idle()
    assert process.terminated and process.waited
    assert not service.status()["worker"]


async def test_tts_external_service_is_never_released(tmp_path, monkeypatch):
    db = Database(tmp_path / "test.db")
    try:
        service = TTSService(db, SimpleNamespace(tts_enabled=True, tts_idle_minutes=1))
        monkeypatch.setattr(service, "port_open", lambda: True)
        assert not await service.release_idle(force=True)
        assert service.status()["portOpen"]
        assert not service.status()["serverRunning"]
    finally:
        db.close()


async def test_tts_idle_releases_only_after_synthesis_finishes(tmp_path):
    db = Database(tmp_path / "test.db")
    try:
        service = TTSService(db, SimpleNamespace(tts_enabled=True, tts_idle_minutes=1))
        process = Process()
        service._server = process
        service._last_used = time.monotonic() - 120
        async with service._synthesis_lock:
            assert not await service.release_idle(force=True)
        assert await service.release_idle()
        assert process.terminated and process.waited
    finally:
        db.close()


def test_game_mode_disables_local_models():
    settings = SimpleNamespace(asr_enabled=True, audio_tags_enabled=True, resource_game_mode=True)
    assert not ASRService(settings).enabled
    assert not AudioTagger(settings).enabled
