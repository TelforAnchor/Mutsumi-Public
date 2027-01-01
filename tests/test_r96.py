"""Synthetic profiles only. A current choice must not cost an episode lookup."""
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest
from test_recollection import memory, NOW, CONVERSATION
from app.companion.recollection import choice_memory, recollect
from app.memory import cognition


def food(profile, text):
    return profile.upsert_claim(category="stable", slot_key="食物偏好" + text[-2:],
                                text="他"+text[1:], evidence_quote=text, anchor_now=NOW).claim


def entry(**extra):
    return dict(dict(kind="concept", keywords=["番茄"], text="他喜欢番茄", scope="用餐",
                     enabled=True, source="", original="", basis="校对", episode=None), **extra)


@pytest.mark.parametrize("cue", ["晚上吃什么", "我们晚上吃什么", "给我推荐一道菜", "帮我点菜"])
async def test_concepts_before_packets(db, store, profile, state, cue):
    stack = memory(db, store, profile, state)
    stack.profile = profile
    first = food(profile, "我不吃香菜")
    second = food(profile, "我喜欢吃鸡蛋")
    stack.recall = AsyncMock(side_effect=AssertionError("should not search packets"))
    hit = await recollect(stack, cue, now=NOW, conversation=CONVERSATION)
    assert hit.mode == "known" and not hit.refs and hit.vector_used is False
    assert set(hit.diagnostic()["claim_ids"]) == {first.id, second.id}
    assert hit.prompt().count("鸡蛋") == hit.prompt().count("香菜") == 1
    stack.recall.assert_not_called()
    assert "鸡蛋" not in choice_memory(stack, "想吃香菜吗", NOW).prompt()
    for q in ["昨天晚上吃什么", "你想吃什么", "给朋友点菜", "我不吃鸡蛋", "我为什么不吃香菜", "上次吃了什么"]:
        assert not choice_memory(stack, q, NOW)


def test_same_food_conflict_is_local(db, store, profile, state):
    stack = memory(db, store, profile, state)
    stack.profile = profile
    for q in ["我不喜欢吃土豆", "我喜欢吃土豆", "我喜欢吃番茄"]:
        food(profile, q)
    result = choice_memory(stack, "帮我点菜", NOW)
    assert "土豆" not in result.prompt() and "番茄" in result.prompt()


async def test_manual_and_history(db, store, profile, state):
    stack = memory(db, store, profile, state)
    stack.profile = profile
    stack.active_conversation = lambda: CONVERSATION
    a = food(profile,"我喜欢吃鸡蛋")
    eid = store.add_episode(day="2026-11-01", time_of_day="晚上", title="汤", summary="他说喜欢酸味。")
    note = entry(source=f"claim:{a.id}", original=a.text, episode=eid)
    assert cognition.change(stack, NOW, 0, note) == 1
    assert cognition.evidence(stack, note["source"])[0]["quote"] == "我喜欢吃鸡蛋"
    assert cognition.inspect(stack, NOW)["revision"] == 1
    with pytest.raises(ValueError):
        cognition.change(stack, NOW, 0, note)
    assert "鸡蛋" not in choice_memory(stack, "帮我点菜", NOW).prompt()
    assert "番茄" in choice_memory(stack, "晚上吃什么", NOW).prompt()
    recalled = await recollect(stack, "我为什么喜欢番茄", now=NOW, conversation=CONVERSATION)
    assert recalled.refs == [dict(kind="episode", id=eid)]
    assert "酸味" in recalled.prompt()
    assert cognition.change(stack, NOW, 1, restore=1)==2
    assert "鸡蛋" in choice_memory(stack, "帮我点菜", NOW).prompt()
    assert profile.get_claim(a.claim_id).text == a.text
    cognition.change(stack, NOW, 2, entry(kind="view", text="她喜欢调酸一点", scope="关键词"))
    assert "调酸" in cognition.background(stack,"番茄")
    assert not cognition.background(stack,"喝什么")
    assert "调酸" not in choice_memory(stack, "帮我点菜", NOW).prompt()


async def test_final_payload_contains_preferences_once(tmp_path, db, store):
    from test_adaptation_workflow import ProfileStore, StateStore, MemoryStack, ReviewModels
    from test_pipeline import _message, _pipeline
    pipeline, models, _ = _pipeline(tmp_path, ["[PASS]"])
    pipeline.settings.data_dir = tmp_path
    stack = MemoryStack(settings=pipeline.settings, clock=pipeline.clock, db=db, store=store,
                        profile=ProfileStore(db), state=StateStore(db), retriever=None, consolidator=None,
                        maintenance=None, backup=None, scheduler=None)
    stack.consolidator = NS(models=ReviewModels({"ids": []}))
    pipeline.memory = stack
    pipeline._recall = AsyncMock(return_value="旧饭局")
    food(stack.profile, "我不吃香菜")
    food(stack.profile, "我喜欢吃鸡蛋")
    await pipeline.handle(_message("晚上吃什么"))
    request = models.calls[-1][0]["content"]
    assert request.count("他不吃香菜") == request.count("他喜欢吃鸡蛋") == 1
    assert "旧饭局" not in request
    pipeline._recall.assert_not_called()


async def test_cognition_admin_endpoints(tmp_path):
    from test_companion_multidevice_sync import companion, web_client
    from app.admin.memory_api import router
    from app.memory.profile import ProfileStore
    with companion(tmp_path) as (ctx, _, app):
        app.include_router(router)
        ctx.memory.profile = ProfileStore(ctx.memory.db)
        ctx.memory.settings = ctx.settings
        ctx.memory.active_conversation = lambda: None
        url = "/api/memory/cognition"
        async with web_client(app) as w:
            assert (await w.get(url)).json()["revision"] == 0
            payload = {"note": entry(), "revision": 0}
            assert (await w.post(url, json=payload)).status_code == 200
            assert (await w.post(url, json=payload)).status_code == 409
            result = await w.post(url+"/preview", json={"text":"晚上吃什么"})
            assert result.json()["items"][0]["text"] == "他喜欢番茄"
            assert (await w.get(url+"/history?before=2")).json()["items"][0]["revision"] == 1
            assert (await w.post(url, json={"undo":1, "revision":1})).status_code == 200
            assert not (await w.get(url)).json()["notes"]
            assert not ctx.memory.db.scalar("SELECT count(*) FROM messages")
