from datetime import datetime, timezone
from unittest.mock import AsyncMock, Mock

from app.companion.autonomy import _explicit_return
from app.companion.modes import policy
from app.config import Settings
from app.tts import TTSService


async def test_ordinary_random_voice_never_cold_starts(tmp_path, monkeypatch):
    settings = Settings(_env_file=None, data_dir=tmp_path, tts_enabled=True, tts_on_demand=True)
    tts = TTSService(None, settings)
    monkeypatch.setattr(tts, "_local_port_open", Mock(return_value=False))
    monkeypatch.setattr(tts, "start_server", AsyncMock())
    await tts.maintain_video(False)
    assert (await tts.synthesize("今天很晴朗。", warm_only=True)).error == "cold_text"
    tts.start_server.assert_not_called()
    assert tts.watch_status()["timings"][-1]["coldText"]
    assert not settings.tts_random_cold_start
    assert policy(settings)["ttsIdleMinutes"] == settings.tts_idle_minutes


async def test_remote_idle_request_propagates_no_cold_start(tmp_path, db):
    from types import SimpleNamespace

    tts = TTSService(db, Settings(_env_file=None, data_dir=tmp_path, remote_tts_enabled=True))
    service = Mock(return_value=(False, b"", "cold_text"))
    tts.remote_bridge = SimpleNamespace(request_remote_tts=service, worker_online=lambda: True)
    result = await tts.synthesize("嗯，晚安。", warm_only=True)
    assert result.error == "cold_text" and service.call_args.kwargs["warm_only"]
    assert not tts.status()["lastError"]


def test_contact_return_requires_explicit_finite_time():
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    for value in (None, 0, True, -1, float("nan"), 181):
        assert not _explicit_return({"next_minutes": value}, now)
    assert _explicit_return({"next_minutes": 15}, now)
    assert _explicit_return({"next_check_at": "2026-01-01T01:00:00+00:00"}, now)
    assert not _explicit_return({"next_check_at": "2026-01-01T01:00:00"}, now)
