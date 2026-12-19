"""正式流程不再由遗留Demo配置切换；摘要仍有独立开关。"""
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from test_pipeline import _message, _pipeline

from app.admin.api import get_context
from app.admin.config_api import router as config_router
from app.admin.life_api import router as life_router
from app.admin.memory_api import router as memory_router
from app.admin.plans_api import router as plans_router
from app.config import CONFIG_FIELDS, Settings
from app.config_store import ConfigStore
from app.services import build


@pytest.fixture
def context(tmp_path):
    ctx = build(Settings(_env_file=None, data_dir=tmp_path, log_level='WARNING', allowed_users=[1]))
    try:
        yield ctx
    finally:
        ctx.memory.db.close()


def test_retired_demo_override_is_ignored_and_cannot_be_saved(db, tmp_path):
    db.execute("INSERT INTO settings(key,value,updated_at) VALUES(?,?,?)",
               ('config.demo_enabled', 'false', '2026-11-05T00:00:00'))
    settings = Settings(_env_file=None, data_dir=tmp_path)
    store = ConfigStore(db)
    assert 'demo_enabled' not in store.load()
    assert store.apply_to(settings) == []
    assert not hasattr(settings, 'demo_enabled')
    applied, rejected = settings.apply_config({'demo_enabled': False})
    assert not applied and 'demo_enabled' in rejected


def test_settings_expose_current_voice_and_summary_controls():
    assert not {'demo_enabled', 'tts_emotion_min_signal', 'tts_cooldown_minutes'} & CONFIG_FIELDS.keys()
    assert {'tts_auto_normal_percent', 'tts_auto_cooldown_minutes', 'system_summary_enabled',
            'adaptive_thinking_enabled'} <= CONFIG_FIELDS.keys()


def test_standard_admin_routes_need_no_mode_controller(context):
    app = FastAPI()
    for router in [config_router, memory_router, plans_router, life_router]:
        app.include_router(router)
    app.dependency_overrides[get_context] = lambda: context
    context.memory.record_message('private:1', 'user', '今天先用文字聊天。')
    with TestClient(app) as client:
        config = client.get('/api/config').json()
        assert 'demo_enabled' not in str(config)
        saved = client.put('/api/config', json={'values': {'demo_enabled': False}}).json()
        assert saved['ok'] is False and 'demo_enabled' in saved['rejected']
        for path in ['/api/memory/system-summary', '/api/plans/semantic-review', '/api/memory/context']:
            result = client.get(path)
            assert result.status_code == 200 and 'runtimeMode' not in result.json()
        voice = client.post('/api/life/voice', json={'enabled': True})
        assert voice.status_code == 200 and voice.json()['voiceMode'] is True


async def test_standard_dialog_uses_context_and_preserves_natural_silence(tmp_path):
    pipeline, models, sender = _pipeline(tmp_path, ['{"text":"……"}'])
    await pipeline.handle(_message())
    await pipeline.drain()
    assert len(models.calls) == 1 and sender.sent[-1][1] == '……'
    assert '【此刻】' in models.calls[0][0]['content']
    assert 'runtimeMode' not in pipeline.snapshot()
    assert not hasattr(pipeline, 'runtime')
