import json
from datetime import datetime, time, timedelta
from types import SimpleNamespace

import pytest

from app.config import Settings
from app.core.clock import Clock
from app.life.arrangements import classify_arrangement
from app.life.threads import add_plan, complete_plan, pending_shares
from app.llm.client import ChatResult
from app.memory.longterm import LongtermSummary
from app.memory.store import MemoryStore


def setup_summary(db, tmp_path):
    store = MemoryStore(db, 'a')
    mid = store.add_message('private:1', 'user', '喜欢吃黄瓜，也喜欢听交响乐。')
    item = {'text': '喜欢吃黄瓜', 'scope': 'stable', 'evidence': [{'message_id': mid, 'quote': '喜欢吃黄瓜'}]}
    class Models:
        calls = 0
        def is_available(self, _name): return True
        async def chat(self, _name, _messages, **_kwargs):
            self.calls += 1
            return ChatResult(text=json.dumps({'items': [item]}, ensure_ascii=False))
    models = Models()
    stack = SimpleNamespace(db=db, world_id='a', settings=Settings(_env_file=None, data_dir=tmp_path),
        clock=Clock('Asia/Shanghai', time(0), time(7)), consolidator=SimpleNamespace(models=models))
    return LongtermSummary(stack), item, store, models


async def test_system_update_preserves_manual_pins_and_has_proof(db, tmp_path):
    summary, _item, store, _models = setup_summary(db, tmp_path)
    store.add_pinned('手工固定', '不要自动更改我的这条原文')
    before = [dict(row) for row in db.query('SELECT * FROM pinned')]
    result = await summary.refresh('private:1', force=True)
    assert result['revision'] == 1 and result['items'][0]['evidence'][0]['at']
    assert [dict(row) for row in db.query('SELECT * FROM pinned')] == before
    assert '喜欢吃黄瓜' in summary.render()


async def test_bad_evidence_preserves_previous_summary(db, tmp_path):
    summary, item, _, _ = setup_summary(db, tmp_path)
    await summary.refresh('private:1', force=True)
    item['evidence'][0]['quote'] = '我没有说过这个'
    result = await summary.refresh('private:1', force=True)
    assert result['status'] == 'error' and result['revision'] == 1
    assert result['items'][0]['text'] == '喜欢吃黄瓜'


async def test_restore_is_version_checked_and_freezes_auto_update(db, tmp_path):
    summary, item, _, models = setup_summary(db, tmp_path)
    await summary.refresh('private:1', force=True)
    item.update(text='喜欢听交响乐', evidence=[{'message_id': item['evidence'][0]['message_id'], 'quote': '喜欢听交响乐'}])
    await summary.refresh('private:1', force=True)
    assert summary.state()['revision'] == 2
    with pytest.raises(ValueError):
        summary.restore(1, 1)
    restored = summary.restore(1, 2)
    assert restored['frozen'] and restored['revision'] == 3 and restored['items'][0]['text'] == '喜欢吃黄瓜'
    await summary.refresh('private:1', force=True)
    assert models.calls == 2


async def test_freeze_during_generation_cannot_be_overwritten(db, tmp_path):
    summary, item, _, models = setup_summary(db, tmp_path)
    async def freeze_while_returning(*_args, **_kwargs):
        summary.freeze(True)
        return ChatResult(text=json.dumps({'items': [item]}, ensure_ascii=False))
    models.chat = freeze_while_returning
    result = await summary.refresh('private:1', force=True)
    assert result['frozen'] and result['revision'] == 0 and not result['items']


async def test_disabled_summary_does_not_run_system_update(db, tmp_path):
    summary, _, _, models = setup_summary(db, tmp_path)
    summary.stack.settings.system_summary_enabled = False
    await summary.refresh('private:1', force=True)
    assert models.calls == 0


@pytest.mark.parametrize(('text','kind'), [('浇黄瓜，练琴','simulated'), ('上学后练吉他','simulated'),
    ('查黄瓜追肥资料','tool'), ('查黄瓜追肥','tool'), ('下载练琴曲谱','tool'),
    ('一起浇黄瓜','pending_review'), ('陪小林去KFC','pending_review')])
def test_arrangement_classification(text, kind):
    assert classify_arrangement(text) == kind


def test_new_pure_daily_plan_completes_but_joint_plan_waits(db):
    now = datetime(2026, 11, 4, 12)
    pure = add_plan(db, now+timedelta(minutes=1), '练琴', now=now, world_id='a')
    joint = add_plan(db, now+timedelta(minutes=1), '陪小林练琴', now=now, world_id='a')
    assert complete_plan(db, pure, now=now+timedelta(minutes=2))
    assert not complete_plan(db, joint, now=now+timedelta(minutes=2))
    assert any(item.id == pure for item in pending_shares(db, world_id='b'))  # 纯角色日常可作共同背景


def test_scoped_completed_arrangement_cannot_enter_other_world(db):
    from app.life.threads import review_plan
    now = datetime(2026, 11, 4, 12)
    joint = add_plan(db, now+timedelta(minutes=1), '陪小林练琴', now=now, world_id='a')
    review_plan(db, joint, action='record', result='用户确认完成', now=now+timedelta(minutes=2))
    assert not pending_shares(db, world_id='b')
    assert pending_shares(db, world_id='a')[0].id == joint
