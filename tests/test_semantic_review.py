import json
from datetime import datetime, time
from types import SimpleNamespace

import pytest

from app.config import Settings
from app.core.clock import Clock
from app.life.plans import add_plan, add_reminder, update_plan
from app.life.semantic_review import PlanReview
from app.llm.client import ChatResult
from app.memory.store import MemoryStore


def setup_review(db, tmp_path, text='今天去了KFC，吃了鸡腿堡', title='去KFC吃饭'):
    settings = Settings(_env_file=None, data_dir=tmp_path)
    clock = Clock('Asia/Shanghai', time(0), time(7))
    pid = add_plan(db, 'a', title, now=datetime(2026, 11, 1, 12))
    mid = MemoryStore(db, 'a').add_message('private:1', 'user', text)
    db.execute("UPDATE messages SET iso='2026-11-04T12:00:00' WHERE id=?", (mid,))
    proposal = {'plan_id': pid, 'expected_revision': 0, 'status': 'done', 'scope': 'whole_plan',
                'occurred_on': '2026-11-04', 'evidence': [{'message_id': mid, 'quote': text.split('，')[0]}],
                'requires_confirmation': False, 'reason': '原话已叙述本次用餐经历'}
    class Models:
        calls = 0
        def is_available(self, _name): return True
        async def chat(self, _name, _messages, **_kwargs):
            self.calls += 1
            return ChatResult(text=json.dumps({'updates': [proposal]}, ensure_ascii=False), model='offline')
    models = Models()
    stack = SimpleNamespace(settings=settings, db=db, world_id='a', clock=clock,
                            consolidator=SimpleNamespace(models=models))
    return PlanReview(stack), proposal, models


async def test_implicit_kfc_completion_closes_and_cancels_reminder(db, tmp_path):
    review, proposal, _ = setup_review(db, tmp_path)
    reminder = add_reminder(db, 'a', 'private:1', datetime(2026, 11, 5), '去KFC', plan_id=proposal['plan_id'])
    result = await review.review('private:1', force=True)
    assert result['results'][0]['applied']
    assert db.scalar('SELECT status FROM plans WHERE id=?', (proposal['plan_id'],)) == 'done'
    assert db.scalar('SELECT cancelled_at FROM reminders WHERE id=?', (reminder,))
    assert db.scalar('SELECT quote FROM plan_events WHERE plan_id=? ORDER BY id DESC', (proposal['plan_id'],)) == '今天去了KFC'
    assert not review.apply([proposal], 'private:1', 'repeat')[0]['applied']


async def test_cancelling_recurring_goal_does_not_record_a_completed_occurrence(db, tmp_path):
    review, proposal, _ = setup_review(db, tmp_path, text='取消每周去KFC的约定', title='每周去KFC')
    proposal['status'] = 'cancelled'
    result = await review.review('private:1', force=True)
    assert result['results'][0]['applied']
    assert db.scalar('SELECT status FROM plans WHERE id=?', (proposal['plan_id'],)) == 'cancelled'
    assert not db.get_meta(f"plan_occurrences:{proposal['plan_id']}:a")


@pytest.mark.parametrize('text', ['还没去KFC', '如果去了KFC', '明天去KFC', '今天去了KFC？'])
async def test_non_evidence_cannot_close(db, tmp_path, text):
    review, proposal, _ = setup_review(db, tmp_path, text=text)
    await review.review('private:1', force=True)
    assert db.scalar('SELECT status FROM plans WHERE id=?', (proposal['plan_id'],)) == 'active'


async def test_historical_evidence_is_preview_until_confirmed(db, tmp_path):
    review, proposal, _ = setup_review(db, tmp_path)
    db.set_meta('continuity_rollout_at', '2026-11-04T13:00:00+08:00')
    result = await review.review('private:1', force=True)
    assert not result['results'][0]['applied']
    assert review.apply([proposal], 'private:1', 'manual', confirmed=True)[0]['applied']


async def test_cross_world_or_assistant_quote_is_rejected(db, tmp_path):
    review, proposal, _ = setup_review(db, tmp_path)
    foreign = add_plan(db, 'b', '去KFC', now=datetime(2026, 11, 1))
    proposal['plan_id'] = foreign
    assert not review.apply([proposal], 'private:1', 'wrong-world')[0]['applied']
    proposal['plan_id'] = add_plan(db, 'a', '另一件事', now=datetime(2026, 11, 1))
    assistant = MemoryStore(db, 'a').add_message('private:1', 'assistant', '今天去了KFC')
    proposal['evidence'][0]['message_id'] = assistant
    assert not review.apply([proposal], 'private:1', 'wrong-source')[0]['applied']


async def test_new_revision_or_subtask_cannot_end_parent(db, tmp_path):
    review, proposal, _ = setup_review(db, tmp_path)
    proposal['scope'] = 'subtask'
    assert not review.apply([proposal], 'private:1', 'subtask')[0]['applied']
    proposal['scope'] = 'whole_plan'
    update_plan(db, proposal['plan_id'], title='重新约定去KFC')
    assert not review.apply([proposal], 'private:1', 'stale')[0]['applied']


async def test_recurrence_records_one_occurrence_and_remains_active(db, tmp_path):
    review, proposal, _ = setup_review(db, tmp_path, title='每周去KFC吃饭')
    result = await review.review('private:1', force=True)
    assert result['results'][0]['applied']
    assert db.scalar('SELECT status FROM plans WHERE id=?', (proposal['plan_id'],)) == 'active'
    assert len(json.loads(db.get_meta(f"plan_occurrences:{proposal['plan_id']}:a"))) == 1


async def test_standard_review_runs_without_mode_controller(db, tmp_path):
    review, proposal, models = setup_review(db, tmp_path)
    result = await review.review('private:1', force=True)
    assert models.calls == 1 and result['results'][0]['applied']
    assert db.scalar('SELECT status FROM plans WHERE id=?', (proposal['plan_id'],)) == 'done'


async def test_history_preview_does_not_write_plan_state(db, tmp_path):
    review, proposal, _ = setup_review(db, tmp_path)
    result = await review.review('private:1', force=True, history=True, dry_run=True)
    assert result['updates'] and 'results' not in result
    assert db.scalar('SELECT status FROM plans WHERE id=?', (proposal['plan_id'],)) == 'active'
