from datetime import timedelta

import pytest
from test_proactive import _allow, _freeze_evening, _planner
from test_proactive import memory as memory_fixture

from app.proactive.silence import evaluate


@pytest.fixture
def memory(tmp_path):
    yield from memory_fixture.__wrapped__(tmp_path)


async def test_perception_does_not_crowd_out_recent_role_event(memory, tmp_path):
    _freeze_evening(memory)
    now = memory.clock.now()
    for kind, note, age in [('note', '旧的生活事件', 72), ('advance', '角色刚整理好琴谱', 1),
                            *[('observation', '屏幕里的网页', 0)] * 16]:
        stamp = (now-timedelta(hours=age)).isoformat()
        memory.db.execute('INSERT INTO life_events(at,kind,note,shareable,created_at) VALUES(?,?,?,1,?)',
                          (stamp, kind, note, stamp))
    planner, sender = _planner(memory, tmp_path)
    planner.evaluate = lambda *args, **kw: _allow()
    memory.consolidator.models.script = ['{"text":"琴谱，放好了。"}']
    result = await planner.run_once(conversation_id='private:1', last_user_at=None, send=True)
    prompt = memory.consolidator.models.calls[0][0]['content']
    assert '角色刚整理好琴谱' in prompt
    assert '屏幕里的网页' not in prompt and '旧的生活事件' not in prompt
    assert result.sent and sender.sent


async def test_no_new_event_can_use_current_state_but_pass_remains_valid(memory, tmp_path):
    _freeze_evening(memory)
    planner, sender = _planner(memory, tmp_path)
    planner.evaluate = lambda *args, **kw: _allow()
    memory.consolidator.models.script = ['[PASS]']
    result = await planner.run_once(conversation_id='private:1', last_user_at=None, send=True)
    prompt = memory.consolidator.models.calls[0][0]['content']
    assert '新的表达不要求发生新的事件' in prompt
    assert '本轮没有近期未分享的角色事件' in prompt
    assert not result.sent and not sender.sent
    assert len(memory.consolidator.models.calls) == 1


def test_outlet_respects_configured_unanswered_limit():
    args = dict(recent_texts=[], minutes_since_user=300, consecutive_unanswered=2)
    assert evaluate('琴谱，放好了。', **args, max_unanswered=3).allow
    assert evaluate('琴谱，放好了。', **args, max_unanswered=2).blocked


async def test_planner_passes_unanswered_setting_to_outlet(memory, tmp_path):
    _freeze_evening(memory)
    planner, sender = _planner(memory, tmp_path, proactive_max_unanswered=3)
    memory.record_message('private:1', 'assistant', '下雨了。', is_proactive=True)
    memory.record_message('private:1', 'assistant', '想起那首曲子。', is_proactive=True)
    planner.evaluate = lambda *args, **kw: _allow()
    memory.consolidator.models.script = ['{"text":"琴谱，放好了。"}']
    result = await planner.run_once(conversation_id='private:1', last_user_at=None, send=True)
    assert result.sent and sender.sent
