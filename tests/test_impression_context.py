"""R91.1 — check what actually gets to the actor, not just the display card."""
import json
from datetime import timedelta

import pytest

from app.llm.client import ChatResult
from app.memory.impression import context, sources
from app.memory.portrait import PortraitStore
from test_r38_dual_pass_and_timeline import CONV, chain, rig, setup_models  # noqa: F401

# ruff: noqa: F811

QUOTE = "等雨小一点我还想去旧书店找那本诗集"
NOTE = "他愿意冒雨再去旧书店找诗集，我有点惊讶。"


def insert(rig, text=QUOTE, age=0, role="user"):
    s = rig.stack
    mid = s.store.add_message(CONV, role, text)
    ts = rig.time.now - timedelta(days=age)
    s.db.execute("UPDATE messages SET iso=?,epoch=? WHERE id=?", (ts.isoformat(), ts.timestamp(), mid))
    return mid


def prepare(rig):
    s = rig.stack
    setup_models(rig)
    rig.models.is_available = lambda slot: slot in ("chat", "summarize")
    p = PortraitStore(s.db, s.world_id, s.store, s.profile, s.state)
    s.state.patch(recent_note="前天在赶一份旧材料", attitude="旧态度", keywords="旧标签")
    s.db.set_meta(p.key, json.dumps({"summary": "旧印象段落", "attitude": "旧态度", "keywords": "旧标签"}))
    return p


def response(mid, text=NOTE, quote=QUOTE):
    return ChatResult(json.dumps(dict(observations=[dict(message_id=mid, quote=quote, text=text)],
                                      keywords="新标签", attitude="新态度"), ensure_ascii=False))


async def test_no_old_label_or_outdated_note_reaches_actor(rig):
    p = prepare(rig)
    s = rig.stack
    await chain.say(rig, "今天中午吃什么？", message_id=44)
    assert not rig.pipeline.stats["errors"]
    prompt = rig.models.chat.await_args.args[1][0]["content"]
    assert all(t not in prompt for t in ("旧印象段落", "旧标签", "旧态度", "前天在赶一份旧材料"))
    assert p.load().summary == "旧印象段落"
    assert not s.portrait_block("今天中午吃什么？", direct=True)


@pytest.mark.parametrize("bad", ["wrong", "invented", "half", "disappeared"])
async def test_manual_fields_and_previous_snapshot_survive_bad_refresh(rig, bad):
    p = prepare(rig)
    p.db.set_meta(p.key + ":manual", '["attitude"]')
    mid = insert(rig)
    async def answer(*args, **kwargs):
        if bad == "disappeared":
            p.db.execute("UPDATE messages SET content='已改' WHERE id=?", (mid,))
        return response(mid + int(bad == "wrong"), "他想让我" if bad == "half" else NOTE,
                        "没有这句话" if bad == "invented" else QUOTE)
    rig.models.chat.side_effect = answer
    await p.reflect(rig.models, force=True, automatic=True, now=rig.time.now)
    rig.models.chat.assert_awaited_once()
    assert p.load().summary == "旧印象段落"
    assert p.db.get_meta(p.key + ":error")
    assert p.db.get_meta(p.key + ":manual") == '["attitude"]'


async def test_grounded_update_and_scoped_delivery(rig):
    p = prepare(rig)
    s = rig.stack
    mid = insert(rig)
    insert(rig, "如果我是个登山家", age=1)
    insert(rig, "她觉得他经常去爬山", role="assistant")
    insert(rig, "已经好久没看的书了", age=16)
    assert [i["message_id"] for i in sources(s.store, rig.time.now)] == [mid]
    rig.models.chat.return_value = response(mid)
    await p.reflect(rig.models, now=rig.time.now)
    assert "旧态度" not in str(rig.models.chat.await_args)
    assert p.load().summary == NOTE
    assert p.load().recent == ""
    assert not context(s, "去吃饭啦")
    assert not context(s, QUOTE)
    assert NOTE in context(s, "旧书店")
    assert NOTE in context(s, "要不要去旧书店")
    assert NOTE in context(s, "你对我的印象是什么", direct=True)
    assert not context(s, "你对我的印象是什么", direct=False)
    assert not context(s, "我想看看旧书店", conversation="private:other")
    rig.settings.portrait_context_mode = "asked"
    assert not context(s, "你还记得旧书店吗", direct=True)
    rig.models.chat.return_value = ChatResult('{"reply_bubbles":["嗯。"],"emotion":"calm"}')
    await chain.say(rig, "你对我有什么印象？", message_id=52)
    assert NOTE in rig.models.chat.await_args.args[1][0]["content"]
    rig.settings.portrait_context_mode = "off"
    assert not context(s, "你对我有什么印象？", direct=True)
    rig.settings.portrait_context_mode = "related"
    rig.time.now += timedelta(days=16)
    assert not context(s, "我想看看旧书店", direct=True)


async def test_summary_only_uses_verified_on_topic_quote_and_never_becomes_query(rig):
    p = prepare(rig)
    s = rig.stack
    mid = insert(rig)
    key = "longterm:" + s.world_id
    data = dict(schema=1, items=[dict(scope="recent", text="他每周必去旧书店",
                evidence=[dict(at=rig.time.now.isoformat(), message_id=mid, quote=QUOTE)])])
    p.db.set_meta(key, json.dumps(data))
    assert not context(s, "今晚一起看电影吧")
    selected = context(s, "那家旧书店")
    assert QUOTE in selected and "每周必去" not in selected
    p.db.set_meta(p.key + ":manual", '["attitude"]')
    assert s.key_info(topic="嗯").count("旧态度") == 1
    rig.time.now += timedelta(days=8)
    assert context(s, "那家旧书店") == "态度（手动固定）旧态度"


@pytest.mark.parametrize("approved", [False, True])
async def test_review_screens_wrong_interpretation_even_with_matching_quote(rig, approved):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    p = prepare(rig)
    mid = insert(rig, "第一次听你说起这件事")
    rig.settings.summary_review_mode = "auto"
    rig.settings.summary_review_model = "review"
    rig.models.slot = lambda name: SimpleNamespace(model="writer")
    rig.models.review_summary = AsyncMock(return_value=ChatResult(json.dumps({"supported": [mid] if approved else []})))
    note = "他说这件事自己刚听到。" if approved else "他说自己一直记着这件事。"
    rig.models.chat.return_value = response(mid, note, "第一次听你说起这件事")
    await p.reflect(rig.models, now=rig.time.now)
    rig.models.review_summary.assert_awaited_once()
    assert not p.db.get_meta(p.key + ":error")
    assert p.load().summary == (note if approved else "")
    assert bool(context(rig.stack, "你怎么看我", direct=True)) == approved
    await p.reflect(rig.models, now=rig.time.now + timedelta(hours=8))
    rig.models.chat.assert_awaited_once()


def test_self_question_backed_by_stable_quote_but_not_everyday_or_recent(rig):
    p = prepare(rig)
    s = rig.stack
    mid = insert(rig, "我特别喜欢写在明信片上的手写字")
    key = "longterm:" + s.world_id
    proof = dict(message_id=mid, at=rig.time.now.isoformat(), quote="我特别喜欢写在明信片上的手写字")
    data = dict(schema=1, items=[dict(scope="stable", text="喜欢手写字", evidence=[proof])])
    p.db.set_meta(key, json.dumps(data))
    assert not context(s, "明天有空吗", direct=True)
    assert "手写字" in context(s, "你怎么看我", direct=True)
    data["items"][0]["scope"] = "recent"
    p.db.set_meta(key, json.dumps(data))
    assert not context(s, "你怎么看我", direct=True)


@pytest.mark.parametrize("cue", ["嘿嘿，小睦准备吃什么", "晚安小睦，一会睡觉啦", "小睦早啊", "我准备去搭车"])
def test_greetings_are_not_evidence_of_a_shared_subject(rig, cue):
    p = prepare(rig)
    quote = "嘿嘿，小睦早点休息，一会我也准备睡觉啦，明天去旧书店。"
    mid = insert(rig, quote)
    item = dict(message_id=mid, quote=quote, at=rig.time.now.isoformat(), text="他惦记着明天去旧书店。")
    p.db.set_meta(p.key, json.dumps({"summary": item["text"], "observations": [item]}))
    assert not context(rig.stack, cue)
    assert "旧书店" in context(rig.stack, "你也去旧书店吗？")


def test_two_short_clues_can_recall_without_a_literal_phrase(rig):
    p = prepare(rig)
    quote = "上课时我画了树叶，后来才画的花瓶。"
    mid = insert(rig, quote)
    item = dict(message_id=mid, quote=quote, at=rig.time.now.isoformat(), text="他先画的是树叶，之后才添上花瓶。")
    p.db.set_meta(p.key, json.dumps({"summary": item["text"], "observations": [item]}))
    assert "树叶" in context(rig.stack, "花瓶和树叶")
    assert not context(rig.stack, "上课时我想吃面")
