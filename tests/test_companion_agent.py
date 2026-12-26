"""伴侣工具回路与持久状态的回归，使用临时库和模拟模型。"""
import json
from datetime import datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from app.companion import state
from app.companion.runtime import chat, execute
from app.config import LLMSlot, Settings
from app.core.clock import Clock
from app.llm.budget import budgeted_slot, thinking_profile
from app.llm.client import ChatResult, LLMClient
from app.memory.stack import build

NOW = datetime(2026, 11, 7, 16, tzinfo=ZoneInfo("Asia/Shanghai"))


def stack_for(db):
    return SimpleNamespace(db=db, world_id="default", life_block=lambda: "练琴",
                           habits_block=lambda: "", store=None)


def scene_stack(db):
    settings = Settings(_env_file=None, data_dir=db.path.parent)
    clock = Clock(settings.timezone, settings.sleep_start, settings.sleep_end)
    clock.now = lambda: NOW
    return build(settings=settings, clock=clock, models=None, db=db)


def tool(name, arguments):
    return ChatResult(text="", tool_calls=[{"id": "call-1", "type": "function",
        "function": {"name": name, "arguments": json.dumps(arguments, ensure_ascii=False)}}],
        prompt_tokens=10, completion_tokens=3)


class Models:
    supports_tool_calls = True
    settings = SimpleNamespace(companion_enabled=True)

    def __init__(self, results):
        self.results = results
        self.calls = []

    async def chat(self, name, messages, **kwargs):
        self.calls.append([dict(item) for item in messages])
        return self.results.pop(0)


async def test_empty_tool_message_is_executed_before_final_character_reply(db):
    models = Models([tool("current_life", {}), ChatResult(text='{"text":"……嗯。"}', prompt_tokens=12)])
    result = await chat(models, [{"role": "system", "content": "人设"}, {"role": "user", "content": "在做什么"}],
                        stack=stack_for(db), conversation="private:1", now=NOW)
    assert result.text == '{"text":"……嗯。"}' and result.prompt_tokens == 22
    assert models.calls[1][-1]["role"] == "tool"
    assert "不懂技术原理" in models.calls[0][0]["content"]
    assert db.scalar("SELECT status FROM companion_runs") == "complete"


async def test_shared_world_followup_only_reaches_its_conversation(db):
    stack = stack_for(db)
    quote = "明天去合奏排练"
    await execute("remember_followup", {"at": (NOW + timedelta(hours=1)).isoformat(),
                  "reason": "问问排练", "quote": quote}, stack=stack, conversation="private:1",
                  source="message:1", source_text=quote, now=NOW)
    for conversation in ("private:1", "private:2"):
        models = Models([ChatResult(text="[PASS]")])
        await chat(models, [{"role": "system", "content": "人设"}], stack=stack,
                   conversation=conversation, now=NOW)
        assert (quote in models.calls[0][0]["content"]) == (conversation == "private:1")


async def test_repeated_tool_reuses_result_and_can_finish(db):
    repeated = tool("current_life", {})
    models = Models([repeated, repeated, ChatResult(text="[PASS]")])
    result = await chat(models, [{"role": "system", "content": "人设"}], stack=stack_for(db),
                        conversation="private:1", now=NOW)
    assert result.text == "[PASS]"
    assert len(models.calls) == 3


async def test_reminder_requires_real_request_and_survives_replay(db):
    stack = stack_for(db)
    args = {"at": "2026-11-07T17:00:00+08:00", "text": "开会", "quote": "五点提醒我开会"}
    kwargs = dict(stack=stack, conversation="private:1", source="message:1", now=NOW)
    first = await execute("remember_reminder", args, source_text="五点提醒我开会", **kwargs)
    second = await execute("remember_reminder", args, source_text="五点提醒我开会", **kwargs)
    assert first["id"] == second["id"]
    assert db.scalar("SELECT COUNT(*) FROM reminders") == 1
    with pytest.raises(ValueError):
        await execute("remember_reminder", args, source_text="不用五点提醒我开会", **kwargs)


async def test_scene_changes_require_current_quote_and_revision(db):
    stack = scene_stack(db)
    args = {"mode": "together", "location": "家门口", "quote": "我到你家门口了", "expected_revision": 0}
    await execute("remember_scene", args, stack=stack, conversation="private:1", source="1",
                  source_text="我到你家门口了", now=NOW)
    assert state.snapshot(stack)["scene"] == "together"
    with pytest.raises(ValueError):
        await execute("remember_scene", args, stack=stack, conversation="private:1", source="2",
                      source_text="我到你家门口了", now=NOW)
    assert state.snapshot(stack)["revision"] == 1


async def test_state_read_refreshes_after_successful_mutation(db):
    args = {"mode": "together", "location": "家门口", "quote": "我到你家门口了", "expected_revision": 0}
    models = Models([tool("current_life", {}), tool("remember_scene", args),
                     tool("current_life", {}), ChatResult(text='{"text":"……嗯。"}')])
    await chat(models, [{"role": "system", "content": "人设"}], stack=scene_stack(db),
               conversation="private:1", now=NOW, source_text="我到你家门口了")
    outcome = json.loads(models.calls[-1][-1]["content"])
    assert outcome["data"]["scene"]["scene"] == "together"
    assert outcome["data"]["scene"]["revision"] == 1


async def test_cancel_scopes_reminders_and_multiple_requests_are_distinct(db):
    stack = stack_for(db)
    kwargs = dict(stack=stack, conversation="private:1", source="message:2", now=NOW)
    first = await execute("remember_reminder", {"at": "2026-11-07T17:00:00+08:00", "text": "开会",
                          "quote": "五点叫我开会"}, source_text="五点叫我开会，六点提醒我吃饭", **kwargs)
    await execute("remember_reminder", {"at": "2026-11-07T18:00:00+08:00", "text": "吃饭",
                  "quote": "六点提醒我吃饭"}, source_text="五点叫我开会，六点提醒我吃饭", **kwargs)
    assert db.scalar("SELECT COUNT(*) FROM reminders") == 2
    args = {"id": first["id"], "quote": "不用叫我开会了"}
    result = await execute("cancel_reminder", args, source_text="不用叫我开会了", **kwargs)
    assert result["cancelled"]
    assert db.scalar("SELECT COUNT(*) FROM reminders WHERE cancelled_at='' AND sent=0") == 1


async def test_free_time_cannot_replace_school_and_updates_actual_life_slot(db):
    from app.life.schedule import default_schedule

    stack = stack_for(db)
    stack.settings = SimpleNamespace(companion_enabled=True)
    # 周一上课和深夜睡眠均不能被自由活动替代。
    for start, end in (("2026-11-09T09:00:00+08:00", "2026-11-09T09:30:00+08:00"),
                       ("2026-11-09T01:00:00+08:00", "2026-11-09T02:00:00+08:00")):
        with pytest.raises(ValueError):
            state.validate_free_time(stack, datetime.fromisoformat(start), datetime.fromisoformat(end))
    args = {"phases": [{"start": "2026-11-07T17:00:00+08:00", "end": "2026-11-07T17:30:00+08:00",
                        "activity": "给黄瓜浇水", "location": "阳台"}]}
    await execute("free_time", args, stack=stack, conversation="private:1", source="m1", source_text="", now=NOW)
    moment = NOW + timedelta(hours=1)
    slot = state.activity_slot(stack, moment, default_schedule().current(moment))
    assert slot.activity == "给黄瓜浇水" and slot.location == "阳台"


def test_legacy_home_scene_survives_overnight_until_departure(db):
    stack = scene_stack(db)
    from app.life.timeline import settle

    role, _ = settle(stack, NOW)
    state.update(stack, {"scene": "together", "scene_confirmed_at": NOW.isoformat(),
                        "scene_phase": role.key, "location": "客厅", "ongoing_action": "靠着肩膀"}, source="m1", now=NOW)
    state.advance_life(stack, NOW + timedelta(hours=13))
    assert state.snapshot(stack)["scene"] == "together"
    # The room changed, but she has not left home. On Monday she commutes.
    state.advance_life(stack, NOW + timedelta(hours=41))
    assert state.snapshot(stack)["scene"] == "remote"
    assert state.snapshot(stack)["history"][-1]["before"]["scene"] == "together"


async def test_unknown_voice_delivery_never_tries_second_file_format(db, tmp_path):
    from app.core.ratelimit import DailyBudget
    from app.qq.sender import Recipient, Sender

    class LostReceipt:
        calls = 0

        async def send_private_msg(self, *_):
            self.calls += 1
            raise TimeoutError("response lost after sending")

    settings = Settings(_env_file=None, data_dir=tmp_path)
    client = LostReceipt()
    sender = Sender(client, settings, DailyBudget(tmp_path / "budget.json", 100), db=db)
    assert not await sender.send_voice(Recipient(user_id=1), b"RIFF....")
    assert client.calls == 1
    assert sender.delivery_status == "unknown"
    assert db.scalar("SELECT status FROM delivery_actions") == "unknown"


async def test_interest_reading_uses_cached_actual_sources(db, monkeypatch):
    import httpx

    from app.companion import reading

    original, calls = httpx.AsyncClient, []
    body = "六根弦，木制共鸣箱。" * 15

    def handler(request):
        calls.append(request)
        if request.url.host == "www.so.com":
            return httpx.Response(200, text='<h3><a href="https://baike.so.com/doc/test.html">古典吉他</a></h3>')
        assert request.url.host == "baike.so.com"
        return httpx.Response(200, text=f'<title>古典吉他</title><article>{body}</article>')

    monkeypatch.setattr(reading.httpx, "AsyncClient", lambda **kw: original(transport=httpx.MockTransport(handler), **kw))
    stack = stack_for(db)
    first = await reading.read(stack, "古典吉他", NOW)
    second = await reading.read(stack, "古典吉他", NOW + timedelta(minutes=2))
    assert first["items"][0]["text"] == body and second["cached"]
    assert len(calls) == 2 and db.scalar("SELECT COUNT(*) FROM companion_readings") == 1
    with pytest.raises(ValueError):
        await reading.read(stack, "吉他Revit代码", NOW)


async def test_late_embedding_cannot_overwrite_an_edited_memory(store):
    from app.memory.consolidate import Consolidator

    fact_id, _ = store.add_fact("以前的文字")

    async def delayed_embedding(_texts):
        store.update_fact(fact_id, text="改正后的文字")
        return [[0.1, 0.2]]

    consolidator = Consolidator(store=store, profile=None, state=None, models=None, clock=None,
                                embedder=delayed_embedding)
    assert await consolidator.backfill_embeddings() == 0
    assert store.db.scalar("SELECT embedding FROM facts WHERE id=?", (fact_id,)) is None
    assert store.get_fact(fact_id).text == "改正后的文字"


def test_life_intention_persists_and_becomes_ready_once(db):
    stack = stack_for(db)
    first = state.schedule(stack, at=NOW + timedelta(hours=1), reason="想把练琴的小进展告诉他", source="1", now=NOW)
    assert first == state.schedule(stack, at=NOW + timedelta(hours=1), reason="想把练琴的小进展告诉他", source="1", now=NOW)
    assert state.advance(db, NOW) == 0
    assert state.advance(db, NOW + timedelta(hours=1)) == 1
    assert state.advance(db, NOW + timedelta(hours=2)) == 0


def test_considering_one_intention_leaves_other_due_intentions_pending(db):
    stack = stack_for(db)
    first = state.schedule(stack, at=NOW + timedelta(hours=1), reason="练琴进展", source="1", now=NOW)
    second = state.schedule(stack, at=NOW + timedelta(hours=1), reason="黄瓜发芽", source="2", now=NOW)
    state.advance(db, NOW + timedelta(hours=2))
    state.finish_ready(stack, NOW + timedelta(hours=2), [first])
    assert db.scalar("SELECT status FROM companion_tasks WHERE id=?", (first,)) == "done"
    assert db.scalar("SELECT status FROM companion_tasks WHERE id=?", (second,)) == "ready"


def test_native_tool_response_has_no_visible_body():
    result = LLMClient._parse_chat({"choices": [{"message": {"content": None,
        "tool_calls": [{"id": "a", "function": {"name": "current_life", "arguments": "{}"}}]}}]},
        1, LLMSlot(base_url="https://example.test", model="qwen-test"))
    assert result.text == "" and result.tool_calls[0]["id"] == "a"


def test_quality_profile_removes_project_cap_but_respects_explicit_off():
    settings = Settings(_env_file=None)
    slot = LLMSlot(base_url="https://example.test", model="qwen-test", enable_thinking=True, thinking_budget=2048)
    with thinking_profile("companion"):
        assert budgeted_slot(slot, "chat", settings).thinking_budget is None
        assert budgeted_slot(slot.model_copy(update={"enable_thinking": False}), "chat", settings).enable_thinking is False
    settings.companion_quality = "custom"
    with thinking_profile("companion"):
        assert budgeted_slot(slot, "chat", settings).thinking_budget == 2048
