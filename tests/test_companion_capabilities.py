"""同一份工具契约贯穿模型发现、执行、回忆引用和审计。只用临时库。"""

import json
from types import SimpleNamespace

import pytest
from test_companion_agent import NOW, Models, stack_for, tool

from app.companion.capabilities import permitted
from app.companion.runtime import chat, execute
from app.llm.client import ChatResult
from app.memory.retrieval import Retriever
from app.memory.stack import MemoryStack


async def test_preview_discovery_and_execution_use_same_contract(db):
    stack = stack_for(db)
    calls = []

    class Preview(Models):
        async def chat(self, name, messages, **kwargs):
            calls.append(kwargs)
            return await super().chat(name, messages, **kwargs)

    models = Preview(
        [
            tool("continue_later", {"at": "2026-11-07T18:00:00+08:00", "reason": "练琴"}),
            ChatResult(text="[PASS]"),
        ]
    )
    await chat(
        models,
        [{"role": "system", "content": "人设"}],
        stack=stack,
        conversation="private:1",
        now=NOW,
        read_only=True,
    )
    assert {t["function"]["name"] for t in calls[0]["tools"]} == {"recall", "read_memory", "current_life", "read_study"}
    assert json.loads(models.calls[-1][-1]["content"])["code"] == "unavailable"
    assert db.scalar("SELECT COUNT(*) FROM companion_tasks") == 0
    assert "remember_reminder" not in permitted(read_only=False, has_input=False)
    assert "remember_reminder" in permitted(read_only=False, has_input=True)


async def test_returned_memory_refs_are_typed_local_and_preview_does_not_change_counts(
    db, store, profile, state
):
    stack = stack_for(db)
    stack.settings = SimpleNamespace(companion_memory_mode="legacy")
    stack.store, stack.state, stack.retriever = store, state, Retriever(store, profile, state)
    stack.recall = MemoryStack.recall.__get__(stack)
    stack.render_block = MemoryStack.render_block.__get__(stack)
    stack.role_snapshot = lambda: SimpleNamespace(character=state.get())
    pid = store.add_episode(day="2026-11-06", time_of_day="下午", title="练琴", summary="排练时的私密细节")
    fid, _ = store.add_fact("喜欢练琴")
    opts = dict(stack=stack, conversation="private:1", now=NOW, source="test", source_text="", read_only=True)
    refs = set()
    with pytest.raises(ValueError, match="先用 recall"):
        await execute("read_memory", {"kind": "episode", "id": pid}, memory_refs={("fact", pid)}, **opts)
    data = await execute("recall", {"query": "练琴"}, memory_refs=refs, **opts)
    assert {"kind": "episode", "id": pid} in data["refs"] and ("fact", fid) in refs
    assert (await execute("read_memory", {"kind": "episode", "id": pid}, memory_refs=refs, **opts))[
        "id"
    ] == pid
    assert tuple(db.query_one("SELECT hit_count,injected_count FROM episodes WHERE id=?", (pid,))) == (0, 0)
    opts["read_only"] = False
    await execute("recall", {"query": "练琴"}, memory_refs=set(), **opts)
    assert tuple(db.query_one("SELECT hit_count,injected_count FROM episodes WHERE id=?", (pid,))) == (1, 1)


@pytest.mark.parametrize("mode", ["legacy", "ondemand"])
async def test_denied_id_can_be_retried_after_search_and_is_not_logged(db, store, mode):
    from app.memory.retrieval import RetrievalResult, RetrievedItem

    stack = stack_for(db)
    stack.settings = SimpleNamespace(companion_memory_mode=mode)
    stack.store = store
    eid = store.add_episode(
        day="2026-11-06", time_of_day="晚上", title="练琴", summary="不能重复写进运维日志的原文"
    )

    async def recall(*a, **kw):
        return RetrievalResult(episodes=[RetrievedItem("episode", eid, "练琴", 0.5, "2026-11-06")])

    stack.recall = recall
    stack.render_block = lambda r, **kw: "练琴"
    args = {"kind": "episode", "id": eid}
    models = Models(
        [
            tool("read_memory", args),
            tool("recall", {"query": "练琴"}),
            tool("read_memory", args),
            ChatResult(text="[PASS]"),
        ]
    )
    await chat(
        models, [{"role": "system", "content": "人设"}], stack=stack, conversation="private:1", now=NOW
    )
    assert json.loads(models.calls[-1][-1]["content"])["data"]["summary"] == "不能重复写进运维日志的原文"
    log = db.scalar("SELECT steps_json FROM companion_runs")
    assert "不能重复写进运维日志的原文" not in log
    assert [s["ok"] for s in json.loads(log)] == [False, True, True]
    assert {s["transport"] for s in json.loads(log)} == {"mcp" if mode == "ondemand" else "local"}
    other = Models([tool("read_memory", args), ChatResult(text="[PASS]")])
    await chat(other, [{"role": "system", "content": "人设"}], stack=stack, conversation="private:1", now=NOW)
    assert not json.loads(other.calls[-1][-1]["content"])["ok"]
