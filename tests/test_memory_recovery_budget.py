"""预算冲突、带投递元数据的失败重试，以及监测不能被读屏记忆掩盖。"""
import json
from datetime import datetime
from types import SimpleNamespace

import httpx
import pytest
from test_memory_consolidate import CONSOLIDATION_JSON, _consolidator

from app.config import LLMSlot, Settings
from app.core.scheduler import JobSpec, Scheduler
from app.health import _consolidation_check
from app.llm.client import LLMClient, LLMError
from app.llm.registry import ModelRegistry
from app.memory.archive import batch_identity, read_raw_archive
from app.memory.consolidate import ConsolidationReport
from app.memory.stack import MemoryStack


@pytest.mark.parametrize('override,thinking,enabled,expected', [
    (None, 12288, True, 16384),
    (512, 12288, True, 12800),
    (8192, 12288, True, 20480),
    (512, None, True, 512),
    (512, 12288, False, 512),
])
async def test_wire_request_reserves_final_answer_without_lowering_thinking(override, thinking, enabled, expected):
    payloads = []

    def respond(request):
        payload = json.loads(request.content)
        payloads.append(payload)
        if payload.get('thinking_budget', 0) >= payload['max_tokens']:
            return httpx.Response(400, json={'error': {'message': 'budget conflict'}})
        return httpx.Response(200, json={'choices': [{'message': {'content': '{"ok":true}'}, 'finish_reason': 'stop'}]})

    client = LLMClient()
    await client._client.aclose()
    client._client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
    slot = LLMSlot(base_url='https://example.test/v1', api_key='test-key', model='qwen4-max-preview',
                   max_tokens=4096, enable_thinking=enabled, thinking_budget=thinking)
    try:
        result = await client.chat(slot, [{'role': 'user', 'content': '{"ok":true}'}],
                                   json_mode=True, max_tokens=override, retries=0)
    finally:
        await client.close()
    assert result.text == '{"ok":true}'
    assert payloads[0]['max_tokens'] == expected
    assert result.request_parameters['max_tokens'] == expected
    assert slot.max_tokens == 4096
    if enabled and thinking:
        assert payloads[0]['thinking_budget'] == thinking


async def test_retry_keeps_delivery_hash_raw_messages_and_one_packet(store, profile, state):
    store.add_message('private:1', 'user', '用语音说晚安。')
    message_id = store.add_message('private:1', 'assistant', '晚安。')
    delivery = {'actual_channel': 'voice', 'requested_channel': 'voice', 'delivery_status': 'sent'}
    store.db.execute('UPDATE messages SET meta_json=? WHERE id=?', (json.dumps(delivery), message_id))
    source = store.unconsolidated_messages()
    identity = batch_identity(store.world_id, source)
    consolidator, models = _consolidator(store, profile, state, [CONSOLIDATION_JSON])
    original_chat = models.chat
    attempts = []

    async def flaky(*args, **kwargs):
        attempts.append(1)
        if len(attempts) == 1:
            raise LLMError('qwen4-max-preview 返回 400', status=400,
                           body=json.dumps({'error': {'code': 'invalid_parameter_error',
                           'message': 'max_completion_tokens [4096] must be greater than thinking_budget [8000]'}}))
        return await original_chat(*args, **kwargs)

    models.chat = flaky
    first = await consolidator.consolidate_pending()
    assert first and not first.ok and 'thinking_budget=8000' in first.error
    assert store.db.scalar('SELECT COUNT(*) FROM messages WHERE consolidated=0') == 2
    assert await consolidator.consolidate_pending() is first  # 自动重试冷却，不请求模型
    assert len(attempts) == 1
    second = await consolidator.consolidate_pending(force=True)
    assert second and second.ok and len(attempts) == 2
    batches = store.db.query('SELECT batch_id,status FROM consolidation_batches')
    assert [(r['batch_id'], r['status']) for r in batches] == [(identity, 'complete')]
    assert store.db.scalar('SELECT COUNT(*) FROM messages') == 2
    assert store.db.scalar('SELECT COUNT(*) FROM messages WHERE consolidated=0') == 0
    assert store.db.scalar('SELECT COUNT(*) FROM episodes') == 1
    packet = store.get_episode(second.episode_id)
    archive = read_raw_archive(store.db.path.parent, packet.raw_archive_ref)
    assert archive[1]['content'] == '晚安。' and archive[1]['delivery'] == delivery
    status = json.loads(store.db.get_meta(f'consolidation:{store.world_id}:status'))
    assert status['ok'] and not status['error'] and status['lastSuccess']
    assert await consolidator.consolidate_pending(force=True) is None


def test_error_diagnostic_does_not_copy_provider_echoed_content():
    error = LLMError('model 返回 400', status=400, body=json.dumps({'error': {
        'code': 'invalid_parameter_error', 'message': 'secret-user-input test-api-key'}}))
    assert 'invalid_parameter_error' in error.diagnostic()
    assert 'secret-user-input' not in error.diagnostic() and 'test-api-key' not in error.diagnostic()


def test_screen_packets_do_not_hide_chat_failure_and_success_clears_it(db, store):
    for _ in range(8):
        store.add_message('private:1', 'user', '晚上好。')
    now = datetime.now().astimezone()
    store.add_episode(day=now.date().isoformat(), time_of_day='晚上', title='读屏', summary='屏幕印象', source='screen')
    context = SimpleNamespace(memory=SimpleNamespace(db=db, scheduler=SimpleNamespace(status=lambda: [])),
                              settings=SimpleNamespace(consolidate_min_messages=8))
    check = _consolidation_check(context, now)
    assert check['status'] == 'warn' and 'lastChatEpisode=—' in check['evidence']
    key = f'consolidation:{store.world_id}:status'
    db.set_meta(key, json.dumps({'ok': False, 'error': 'HTTP 400 budget conflict'}))
    check = _consolidation_check(context, now)
    assert check['status'] == 'fail' and 'budget conflict' in check['detail']
    db.set_meta(key, json.dumps({'ok': True, 'error': ''}))
    store.add_episode(day=now.date().isoformat(), time_of_day='晚上', title='聊天', summary='聊天归纳')
    assert _consolidation_check(context, now)['status'] == 'ok'


async def test_scheduler_records_business_failure_and_still_checks_other_worlds():
    visited = []

    async def failed(**kwargs):
        visited.append('a')
        return ConsolidationReport(error='HTTP 400 budget conflict')

    async def succeeded(**kwargs):
        visited.append('b')
        return ConsolidationReport(ok=True)

    stacks = [SimpleNamespace(world_id='a', consolidate_now=failed),
              SimpleNamespace(world_id='b', consolidate_now=succeeded)]
    memory = SimpleNamespace(all_world_stacks=lambda: stacks)
    scheduler = Scheduler()
    scheduler.add(JobSpec(name='consolidate', title='记忆归纳', run=lambda: MemoryStack._job_consolidate(memory)))
    state = await scheduler.trigger('consolidate')
    assert visited == ['a', 'b']
    assert state.failures == 1 and 'budget conflict' in state.last_error


async def test_background_timeout_reaches_transport_and_explicit_limit_wins(tmp_path):
    timeouts = []

    def respond(request):
        timeouts.append(request.extensions['timeout'])
        return httpx.Response(200, json={'choices': [{'message': {'content': '{}'}}]})

    settings = Settings(_env_file=None, data_dir=tmp_path, llm_summarize_api_key='test-key',
                        llm_summarize_model='qwen4-max-preview')
    client = LLMClient(timeout=120)
    await client._client.aclose()
    client._client = httpx.AsyncClient(transport=httpx.MockTransport(respond), timeout=120)
    registry = ModelRegistry(settings, client)
    try:
        await registry.chat('summarize', [{'role': 'user', 'content': 'test'}], retries=0)
        await registry.chat('summarize', [{'role': 'user', 'content': 'test'}], timeout=25, retries=0)
    finally:
        await client.close()
    assert timeouts[0]['read'] == 300 and timeouts[0]['connect'] == 15
    assert timeouts[1]['read'] == 25 and timeouts[1]['connect'] == 15
