"""R37 deterministic integration tests. No network, private history or delivery."""
import asyncio
import json
import random
import sqlite3
import subprocess
import sys
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import test_phase2_state_chain as chain
from test_adaptation import _payload
from test_companion_agent import tool

from app.companion.recollection import Recollection
from app.life.templates import current_phase, plan_revision
from app.llm.client import ChatResult
from app.llm.guard import inspect
from app.llm.output import parse_reply
from app.llm.pipeline import Turn
from app.memory.adaptation import AdaptationStore
from app.memory.db import Database
from app.memory.profile import _polarity_conflict, _similar
from tools import eval_association, eval_autonomy, eval_persona_baseline

rig = chain.rig


def test_clock_and_expiration(state):
    now = chain.at(7, 10, 0)
    state.patch(mood_updated_at=now.isoformat(), remaining_turns=2, mood_reason="练琴", sub_mood="紧张",
                intensity=80, half_life_minutes=45)
    assert state.get().mood_updated_at == now.isoformat()
    assert state.decay_emotion(now=now + timedelta(minutes=45)).intensity == 60
    assert state.consume_turn().remaining_turns == 1
    end = state.consume_turn()
    assert (end.remaining_turns, end.sub_mood, end.mood_reason) == (0, "", "")


@pytest.mark.parametrize("emotion,signal", [("worried", 1), ("shy", 0), ("annoyed", 0), ("sad", -1), ("calm", -1)])
def test_tension(rig, emotion, signal):
    state = rig.stack.state
    initial = state.patch(tension_level=98)
    rig.stack.apply_turn_emotion(emotion, signal)
    assert state.get().tension_level == 100
    rig.stack.apply_turn_emotion("happy", 1)
    assert state.get().tension_level == 96
    state.patch(tension_level=27)
    rig.stack.apply_turn_emotion("calm", 1)
    assert state.get().tension_level == 25
    assert initial.relationship_stage == state.get().relationship_stage


async def test_fresh_feeling_and_next_delivery(rig):
    rig.models.supports_tool_calls = True
    plan = rig.stack.role_snapshot().plan
    args = {"phase_id": current_phase(plan, rig.time.now)["phase_id"], "expected_revision": plan_revision(plan),
            "feeling": "有点紧张", "reason": "明天要演出"}
    rig.models.chat.side_effect = [tool("feel_life", args), ChatResult(text='{"text":"嗯。","emotion":"shy"}')]
    await chain.say(rig, "明天演出吗？")
    state = rig.stack.state.get()
    assert state.remaining_turns == 3 and state.sub_mood == args["feeling"]
    assert state.mood_updated_at == rig.time.now.isoformat()
    assert state.tension_level > 25
    rig.models.chat.side_effect = None
    rig.models.supports_tool_calls = False
    await chain.say(rig, "知道了", message_id=2)
    assert rig.stack.state.get().remaining_turns == 2
    rig.sender.send_bubbles.return_value = False
    await chain.say(rig, "好", message_id=3)
    assert rig.stack.state.get().remaining_turns == 2
    await rig.pipeline.drain()


@pytest.mark.parametrize("before,after", [
    ("喜欢", "不喜欢"), ("吃", "不吃"), ("会", "不会"), ("有", "没有"), ("想", "不想"),
    ("喝", "不喝"), ("爱", "不爱"), ("能", "不能"), ("是", "不是"), ("已经", "不再"),
    ("以前喜欢", "现在不喜欢"),
])
def test_reversals(before, after):
    assert _polarity_conflict(before, after) and _polarity_conflict(after, before)
    assert not _similar(before, after)
    assert _similar(after, after)


@pytest.mark.parametrize("base", ["", "我现在每天早上都"])
def test_profile_history(profile, db, base):
    def save(word):
        return profile.upsert_claim(category="habit", slot_key="咖啡", text=base + word + "喝无糖冰美式咖啡")
    first = save("喜欢")
    second = save("不喜欢")
    assert second.action == "superseded" and second.superseded_claim_id == first.claim_id
    assert db.scalar("SELECT status FROM claims WHERE claim_id=?", (first.claim_id,)) == "superseded"
    assert save("不喜欢").claim_id == second.claim_id


@pytest.mark.parametrize("bad", ["", "我是AI", "语音发不了。"])
async def test_tool_fact_on_each_retry(rig, bad):
    rig.models.supports_tool_calls = True
    text = "明天八点提醒我拿药"
    args = {"at": chain.at(8, 8, 0).isoformat(), "text": "拿药", "quote": text}
    rig.models.chat.side_effect = [tool("remember_reminder", args), ChatResult(text=bad),
                                   ChatResult(text='{"text":"嗯，八点。"}')]
    turn = Turn("private:100", text, messages=[{"role": "system", "content": "人设"}, {"role": "user", "content": text}],
                scene_evidence=text, context_manifest={"voice_requested": True})
    await rig.pipeline._generate(turn, stack=rig.stack)
    prompt = rig.models.chat.call_args.args[1][-1]["content"]
    assert all(t in prompt for t in ("本轮已完成的工具事实", "remember_reminder", "remembered", "拿药"))
    assert turn.diagnostics["llm_calls"] == 3 and turn.repairs == 1
    assert rig.stack.db.scalar("SELECT COUNT(*) FROM reminders") == 1


@pytest.mark.parametrize("text", ["剧本放哪儿了？", "你也在用 AI 吗？", "台词本在桌上。"])
def test_everyday_and_hidden(text):
    reply = parse_reply(json.dumps({"text": text, "inner_thought": "其实……不过算了。"}, ensure_ascii=False))
    assert not inspect(reply, current="").hard


@pytest.mark.parametrize("text", ["我是AI", "作为 AI", "AI助手", "角色扮演", "按照我的剧本", "其实我在。"])
def test_hard(text):
    assert inspect(parse_reply(json.dumps({"reply_bubbles": [text]}, ensure_ascii=False))).hard


async def test_hidden_transition_never_retries(rig):
    from app.companion.expression import checked_reply

    raw = '{"reply_bubbles":["好。"],"inner_thought":"其实想留下。"}'
    rig.models.chat.return_value = ChatResult(text=raw)
    turn = Turn("private:100", "等等我", messages=[{"role": "user", "content": "等等我"}])
    reply, _ = await rig.pipeline._generate(turn)
    assert reply.outgoing() == "好。" and turn.repairs == 0
    assert (await checked_reply(rig.models, turn.messages, raw)).outgoing() == "好。"
    assert rig.models.chat.await_count == 1


def test_existing_benchmark_table(tmp_path):
    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    try:
        conn.execute("CREATE TABLE benchmark_logs (id INTEGER PRIMARY KEY, created_at TEXT, total_ms INTEGER)")
        conn.execute("INSERT INTO benchmark_logs VALUES (1, '2026-12-14', 195)")
        conn.commit()
    finally:
        conn.close()
    for _ in range(2):
        db = Database(path)
        try:
            assert db.scalar("SELECT stages_json FROM benchmark_logs WHERE total_ms=195") == "{}"
        finally:
            db.close()


async def test_failed_tool_retry_is_not_success(rig):
    rig.models.supports_tool_calls = True
    rig.models.chat.side_effect = [tool("remember_reminder", {}), ChatResult(text="我是AI"),
                                   ChatResult(text='{"text":"没记上。"}')]
    turn = Turn("private:100", "提醒我", messages=[{"role": "system", "content": "人设"}])
    await rig.pipeline._generate(turn, stack=rig.stack)
    assert not turn.tool_receipts[0]["ok"]
    assert "invalid_request" in rig.models.chat.call_args.args[1][-1]["content"]
    assert rig.stack.db.scalar("SELECT COUNT(*) FROM reminders") == 0


async def test_stages_include_habit_and_voice(rig, db):
    AdaptationStore(db, rig.stack.world_id).create_manual(_payload([]), activate=True)

    async def synthesize(*args, **kwargs):
        await asyncio.sleep(0.01)
        return SimpleNamespace(ok=True, audio=b"test")

    rig.pipeline.tts = SimpleNamespace(enabled=True, synthesize=synthesize)
    rig.sender.send_voice = AsyncMock(return_value=True)
    rig.models.chat.side_effect = [ChatResult(text='{"ids":[1]}'),
                                   ChatResult(text='{"text":"听到了。","delivery_channel":"voice"}')]
    await chain.say(rig, "发条语音吧")
    stages = json.loads(db.scalar("SELECT stages_json FROM benchmark_logs ORDER BY id DESC LIMIT 1"))
    assert stages["llm_calls"] == 2
    assert stages["total_end_to_end_ms"] >= stages["tts_ms"] >= 5
    assert all(stages[key + "_ms"] >= 0 for key in ("perceive", "recall", "habit", "generate", "tool", "retry", "deliver"))
    assert rig.sender.send_voice.await_count == 1
    await rig.pipeline.drain()


async def test_hybrid_probe(monkeypatch):
    from app.companion.recollection import recollect

    assert eval_association.recollect is eval_autonomy.recollect is recollect
    hit = Recollection("association", entries=[{"kind": "episode", "date": "昨天", "text": "鹿", "id": 8}], anchor_ids=[8])
    mock = AsyncMock(side_effect=[hit, Recollection(), Recollection()])
    monkeypatch.setattr(eval_association, "recollect", mock)
    assert await eval_association.probe(None, "鹿", now=chain.at(7, 9, 0), conversation="test") is hit
    assert mock.await_count == 3


def test_offline_cli():
    result = subprocess.run([sys.executable, "tools/eval_persona_baseline.py", "--offline"],
                            capture_output=True, check=True, timeout=30)
    assert b"20/20" in result.stdout


async def test_blind_order_and_length_bias():
    first = set()

    async def ask(role, case, answers):
        if role != "judge":
            return "短" if role == "baseline" else "很长的回复"
        first.add(answers["A"])
        return json.dumps({"winner": max(answers, key=lambda key: len(answers[key])), "reason": "test"})

    result = await eval_persona_baseline.compare(ask, random.Random(37))
    assert len(first) == 2 and result["wins"]["candidate"] == 20 and result["length_bias_warning"]
