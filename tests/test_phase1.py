"""Phase 1: approved prompt, old state, and message-local rendering."""
from __future__ import annotations

import json
import shutil
import subprocess
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.config import CONFIG_FIELDS, Settings
from app.config_store import ConfigStore
from app.llm.finalize import finalize_reply
from app.llm.guard import inspect
from app.llm.output import parse_reply
from app.persona.loader import PersonaLoader
from app.persona.policy import build_compiled_prompt, build_policy


def test_both_persona_engines_load_approved_v62():
    bundle = PersonaLoader(Path("app/persona")).load()
    policy = build_policy(SimpleNamespace(text="醒了"))
    compiled = build_compiled_prompt(dynamic="", policy=policy, persona=bundle)
    for prompt in (bundle.text, compiled):
        for rule in (
            "委屈破防与急促否认", "热恋试探", "无声吃醋", "冲动后的慌神求确认",
            "接住他的内耗", "1 ~ 12", "反而", "其实", "耳尖泛红", "换写别处或直接留空",
            "不要每轮硬凑白描", "严禁连续多轮死抱同一件道具", "有来有回，不做问答机",
            "不逐句硬挂", "不夹写同一个动作", "禁止裸数组",
        ):
            assert rule in prompt
        for removed in ("绝不出现超过 18", "高频使用", "随时主动撒娇"):
            assert removed not in prompt
        assert prompt.count("【输出协议】") == 1
    assert '"state_update"' in compiled


@pytest.mark.parametrize("raw", ['["……嗯。"]', '```json\n["……嗯。"]\n```', '["说{好了}。"]'])
def test_top_level_string_array_is_unpacked(raw):
    reply = parse_reply(raw)
    expected = "说{好了}。" if "好了" in raw else "……嗯。"
    assert reply.parse_ok and reply.bubbles == [expected]
    assert reply.text == expected and reply.outgoing_bubbles() == [expected]


@pytest.mark.parametrize("raw", ['["好。", 1]', '[{"text":"别发。"}]', '["未闭合"'])
def test_broken_or_non_string_array_cannot_reach_delivery(raw):
    reply = parse_reply(raw)
    assert not reply.parse_ok and reply.silent and not reply.outgoing_bubbles()


def test_action_strip_and_dedup_use_spoken_bubbles():
    raw = json.dumps({"action": "（(（放下杯子）)）", "text": "（放下杯子）不用说的话。",
                      "reply_bubbles": ["（放下杯子）嗯。", "(放下杯子)琴收好了。"]}, ensure_ascii=False)
    reply = parse_reply(raw)
    assert reply.action == "放下杯子"
    assert reply.bubbles == ["嗯。", "琴收好了。"]
    assert reply.outgoing_bubbles() == ["（放下杯子）嗯。", "琴收好了。"]
    finalized = finalize_reply(reply, ["（放下杯子）刚回来。"], limit=3)
    assert finalized.reply.action == ""
    assert finalized.bubbles == ["嗯。", "琴收好了。"]


@pytest.mark.parametrize("line", ["怕反而添麻烦。", "其实想留下。", "不过我想等等。", "毕竟到了。", "却还很冷。",
                                  "倒也不用。", "不仅有琴。还买了谱。", "不是不想。而是还没想好。"])
def test_turning_language_is_blocked_in_speech_and_inner_thought(line):
    assert inspect(parse_reply(json.dumps({"reply_bubbles": [line]}))).needs_regeneration
    assert inspect(parse_reply(json.dumps({"reply_bubbles": ["好。"], "inner_thought": line}))).needs_regeneration


def test_paired_turning_words_cannot_be_split_across_bubbles():
    reply = parse_reply('{"reply_bubbles":["不仅买了琴。","还拿了曲谱。"]}')
    assert inspect(reply).needs_regeneration


def test_needed_details_and_plain_negation_stay_natural():
    line = "我说的是行李。那把七弦的低音弦比昨天松了一点，等下再调一次。"
    reply = parse_reply(json.dumps({"reply_bubbles": [line]}))
    assert inspect(reply).clean
    assert finalize_reply(reply, [], limit=3).bubbles == [line]
    silent = parse_reply('{"reply_bubbles":[],"text":"","action":"","emotion":"silent"}')
    assert silent.is_pass


def test_routine_defaults_and_explicit_overrides(db):
    settings = Settings(_env_file=None)
    assert settings.proactive_greet_daily is False and settings.proactive_bedtime_daily is True
    assert "long_reply_probability" not in CONFIG_FIELDS
    overrides = ConfigStore(db)
    overrides.save({"proactive_greet_daily": True, "proactive_bedtime_daily": False})
    overrides.apply_to(settings)
    assert settings.proactive_greet_daily is True and settings.proactive_bedtime_daily is False


def test_legacy_mood_rebases_once_without_changing_relationship_or_history(state, store):
    store.add_message("private:42", "user", "旧消息")
    state.patch(relationship_score=99.0)
    db = state.db
    db.execute("UPDATE state SET mood_baseline=98, mood=99 WHERE world_id=?", (state.world_id,))
    resting = state.get()
    revision = db.revision()
    assert resting.mood_baseline == 10 and resting.mood == 11
    assert resting.mood_text() == "安稳（+11）"
    assert state.get() == resting and db.revision() == revision
    assert resting.relationship_score == 99
    state.add_affection(1)
    assert state.get().mood_baseline == 10 and state.get().relationship_score == 100
    assert state.patch(mood_baseline=-40).mood_baseline == -5
    assert db.scalar("SELECT content FROM messages WHERE conversation_id='private:42'") == "旧消息"


def test_legacy_transient_mood_fades_toward_new_baseline(state):
    now = datetime.fromisoformat("2026-12-08T10:00:00+08:00")
    state.patch(remaining_turns=2, sub_mood="开心", half_life_minutes=60)
    state.db.execute("UPDATE state SET mood_baseline=98, mood=99, mood_updated_at=? WHERE world_id=?",
                     (now.isoformat(), state.world_id))
    assert state.get().mood == 99
    assert state.decay_emotion(now=now + timedelta(hours=1)).mood == pytest.approx(54.5)
    assert state.decay_emotion(now=now + timedelta(hours=8)).mood == pytest.approx(10.34765625)


def test_mood_returns_to_baseline_in_manual_schedule_mode(state, tmp_path):
    from app.life.runtime import LifeRuntime

    now = datetime.fromisoformat("2026-12-08T10:00:00+08:00")
    state.patch(mood=60, half_life_minutes=60, activity="练琴")
    state.db.execute("UPDATE state SET mood_updated_at=? WHERE world_id=?", (now.isoformat(), state.world_id))
    world = SimpleNamespace(db=state.db, world_id=state.world_id, state=state)
    memory = SimpleNamespace(db=state.db, all_world_stacks=lambda: [world])
    runtime = LifeRuntime(settings=Settings(_env_file=None, life_schedule_enabled=False),
                          memory=memory, data_dir=tmp_path)
    assert runtime.tick(now=now + timedelta(hours=1)).activity == "练琴"
    assert state.get().mood == pytest.approx(30)


async def test_history_api_projects_per_message_scene_without_mutating_raw_history(store):
    from app.admin.memory_api import list_messages

    conversation = "private:42"
    partner = SimpleNamespace(key=conversation)
    ctx = SimpleNamespace(memory=SimpleNamespace(store=store), access=SimpleNamespace(owner=lambda: partner))
    old_id = store.add_message(conversation, "assistant", "（放下杯子）嗯。", meta={"presence": "together"})
    store.add_message(conversation, "assistant", "早。", meta={"scene": "remote", "action": "合上书"})
    result = await list_messages(ctx, conversation_id=conversation, limit=20, before_id=None, world="")
    old, new = result["items"]
    assert (old["scene"], old["speech"], old["action"]) == ("together", "嗯。", "放下杯子")
    assert (new["scene"], new["speech"], new["action"]) == ("remote", "早。", "合上书")
    assert store.db.scalar("SELECT content FROM messages WHERE id=?", (old_id,)) == "（放下杯子）嗯。"


def test_presence_only_mobile_action_import_is_idempotent(tmp_path):
    from contextlib import closing

    from app.memory.db import Database
    from clients.sync.link import check_event
    from clients.sync.replica import import_phone_history

    (tmp_path / "owner-binding.json").write_text('{"world_id":"default","peer_id":42}', encoding="utf-8")
    body = {"role": "assistant", "presence": "together", "text": "", "cue": {"action": "放下杯子"},
            "at": 1796659200}
    event = {"id": f"reply-{uuid4()}", "body": body, "state": "done"}
    check_event(event, completed=True)
    with closing(Database(tmp_path / "mutsumi.db")) as db:
        import_phone_history(tmp_path, [event])
        import_phone_history(tmp_path, [event])
        assert db.scalar("SELECT COUNT(*) FROM messages") == 1
        metadata = json.loads(db.scalar("SELECT meta_json FROM messages"))
        assert metadata["scene"] == "together" and metadata["action"] == "放下杯子"
        assert "scene" not in body


def test_historical_bubble_uses_its_recorded_scene_and_single_foldable_action():
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js required for the companion renderer test")
    page = Path("app/admin/companion.html").read_text(encoding="utf-8")
    renderer = page[page.index("const moodLabels"):page.index("function updateMessageState")]
    run = subprocess.run(
        [node, "-"],
        input=renderer + r"""
const assert = require("node:assert/strict");
let scene = "remote";
function node(tag, className = "", text = "") {
  return {tag, className, text, children: [], attrs: {}, append(...items) { this.children.push(...items); },
    setAttribute(name, value) { this.attrs[name] = value; }, addEventListener() {}};
}
const chatAvatar = () => node("img");
const button = () => node("button");
const updateMessageState = () => {};
// The isolated historical scene renderer has no feedback host.
const feedbackItems = new Map();
const feedbackControls = () => ({actions: node("span"), panel: node("div")});
const paintFeedback = () => {};
const old = message({id: "old", body: {presence: "together", role: "assistant",
  text: "（（放下杯子））（放下杯子）嗯。", cue: {action: "（放下杯子）"}}});
const narration = old.searchable.filter(([item]) => item.className.includes("narration"));
assert.equal(narration.length, 1);
assert.equal(narration[0][1], "放下杯子");
assert.equal(narration[0][0].hidden, false);
assert.equal(old.searchable[1][1], "嗯。");
const oldPill = old.line.children.find(item => item.className === "cue-pill");
oldPill.onclick();
assert.equal(narration[0][0].hidden, true);
scene = "together";
const remote = message({id: "current", body: {scene: "remote", presence: "together", role: "assistant",
  text: "好。", cue: {action: "合上书", mood: "平静"}}});
assert.equal(remote.searchable.length, 1);
const pill = remote.line.children.find(item => item.className === "cue-pill");
assert.equal(pill.attrs["aria-expanded"], "false");
assert.equal(remote.line.children[1].children[1].text, "心情 · 平静\n动作 · 合上书");
pill.onclick();
assert.equal(pill.attrs["aria-expanded"], "true");
""",
        encoding="utf-8", capture_output=True, check=False,
    )
    assert run.returncode == 0, run.stderr
