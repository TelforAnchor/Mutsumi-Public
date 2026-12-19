"""重放用户报告的主动消息；所有发送和模型均为离线替身。"""
import json
from datetime import timedelta

import pytest
from test_proactive import _freeze_evening, _planner
from test_proactive import memory as _memory_fixture

from app.life.plans import add_plan, due_checks
from app.proactive.plan_context import asked_selected_plan, choose_check, stale_temporary
from app.proactive.planner import Decision
from app.proactive.silence import evaluate, leaks_plan_fields

BAD = "（双手交叠压在铁皮饭盒盖上，肩背微弓挡住漏风的方向）天风大，盖子有些翻翘。\n《肉夹馍》，进度是。"


@pytest.fixture
def memory(tmp_path):
    yield from _memory_fixture.__wrapped__(tmp_path)


@pytest.mark.parametrize("text", [BAD, "《设计稿》，进度为。", "plan_check_id: 22", "到期关心：设计稿", "进度是。"])
def test_internal_plan_fragments_are_blocked(text):
    assert leaks_plan_fields(text)
    assert evaluate(text, recent_texts=[], minutes_since_user=300, consecutive_unanswered=0).blocked


@pytest.mark.parametrize("text", ["设计稿画完了吗？", "《三体》看到哪儿了？", "项目进度是正常的。", "肉夹馍吃了吗？"])
def test_normal_titles_and_complete_sentences_are_allowed(text):
    assert not leaks_plan_fields(text)


async def test_life_share_does_not_inject_old_food_plan(memory, tmp_path):
    _freeze_evening(memory)
    now = memory.clock.now()
    pid = add_plan(memory.db, memory.world_id, "中午带肉夹馍给若叶睦", now=now-timedelta(days=5))
    planner, sender = _planner(memory, tmp_path)
    planner.evaluate = lambda *args, **kw: Decision(True, trigger="生活状态", intent="分享此刻的事")
    memory.consolidator.models.script = [json.dumps({"text": "窗边的琴收好了。"}, ensure_ascii=False)]
    await planner.run_once(conversation_id="private:1", last_user_at=None, send=True)
    prompt = memory.consolidator.models.calls[0][0]["content"]
    assert "中午带肉夹馍" not in prompt
    assert "提到计划标题" not in prompt
    assert sender.sent and memory.db.scalar("SELECT status FROM plans WHERE id=?", (pid,)) == "active"


async def test_reported_reply_never_reaches_sender_or_memory(memory, tmp_path):
    _freeze_evening(memory)
    planner, sender = _planner(memory, tmp_path)
    planner.evaluate = lambda *args, **kw: Decision(True, trigger="生活状态")
    memory.consolidator.models.script = [json.dumps({"text": BAD}, ensure_ascii=False)]
    shown = []
    planner.on_reply = lambda *args: shown.append(args)
    result = await planner.run_once(conversation_id="private:1", last_user_at=None, send=True)
    assert not result.sent and not sender.sent and not shown
    assert "内部计划字段" in result.blocked_reason
    assert not memory.db.scalar("SELECT COUNT(*) FROM messages WHERE role='assistant'")


def test_old_temporary_plan_is_skipped_without_mutation(memory):
    _freeze_evening(memory)
    now = memory.clock.now()
    old = add_plan(memory.db, memory.world_id, "中午带肉夹馍给若叶睦", now=now-timedelta(days=5))
    active = add_plan(memory.db, memory.world_id, "交设计稿", now=now-timedelta(days=2))
    assert choose_check(memory.db, memory.world_id, now).id == active
    assert memory.db.scalar("SELECT status FROM plans WHERE id=?", (old,)) == "active"


async def test_natural_paraphrase_marks_only_selected_plan_after_delivery(memory, tmp_path):
    _freeze_evening(memory)
    now = memory.clock.now()
    first = add_plan(memory.db, memory.world_id, "交设计稿", now=now-timedelta(days=2))
    second = add_plan(memory.db, memory.world_id, "复习英语", now=now-timedelta(days=1))
    planner, sender = _planner(memory, tmp_path)
    planner.evaluate = lambda *args, **kw: Decision(True, trigger="近期记忆")
    raw = json.dumps({"text": "设计稿交了吗？", "plan_check_id": first}, ensure_ascii=False)
    memory.consolidator.models.script = [raw, raw]
    sender.allow = False
    await planner.run_once(conversation_id="private:1", last_user_at=None, send=True)
    assert first in {p.id for p in due_checks(memory.db, memory.world_id, now=now)}
    sender.allow = True
    await planner.run_once(conversation_id="private:1", last_user_at=None, send=True)
    assert {p.id for p in due_checks(memory.db, memory.world_id, now=now)} == {second}


def test_tomorrow_plan_and_metadata_validation(memory):
    _freeze_evening(memory)
    now = memory.clock.now()
    pid = add_plan(memory.db, memory.world_id, "明天交设计稿", now=now-timedelta(days=1))
    plan = next(p for p in due_checks(memory.db, memory.world_id, now=now) if p.id == pid)
    assert not stale_temporary(plan, now)
    assert stale_temporary(plan, now+timedelta(days=1))
    assert not asked_selected_plan(plan, json.dumps({"plan_check_id": pid}), "天气冷吗？")
