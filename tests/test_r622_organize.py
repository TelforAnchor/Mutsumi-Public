"""Temporary database only. Never connect to production or send a message."""

import json
from datetime import time
from types import SimpleNamespace

import pytest

from app.core.clock import Clock
from app.llm.client import ChatResult
from app.memory import organize as o
from app.memory.consolidate import Consolidator
from app.memory.retrieval import Retriever
from app.memory.store import StoredMessage
from app.memory.summary_review import evidence_only


@pytest.mark.parametrize(
    ("texts", "ids", "want"),
    [
        (["我打算周末买车票。"], [1], "打算"),
        (["甲" * 241 + "我取消了计划"], [1], "未覆盖"),
        (["好"] * 4 + ["我取消了计划"], [], "取消"),
        (["甲" * 239, "乙" * 239, "丙" * 65 + "取消约定"], [1, 2, 3], "取消约定"),
        (["甲" * 240], [1], "甲" * 240),
        (["甲" * 241], [1], "未覆盖"),
        (["甲" * 240, "乙" * 240, "丙" * 60], [1, 2, 3], "甲"),
        (["甲" * 240, "乙" * 240, "丙" * 61], [1, 2, 3], "丙"),
        (["我们去看展", "我没买票，先取消吧"], [1], "没买票"),
        (["我们去看展", "甲" * 245 + "。取消晚餐，看展照旧。"], [1], "取消晚餐，看展照旧"),
    ],
)
def test_fallback(texts, ids, want):
    batch = [StoredMessage(i + 1, "user", t, "", "", 0) for i, t in enumerate(texts)]
    info = {"evidence": [{"id": i} for i in ids]}
    out = evidence_only(batch, info)
    assert want in out and len(info["coverage"]["used"]) <= 4
    if sum(map(len, texts)) == 541:
        assert "甲" not in out


class Models:
    settings = SimpleNamespace(
        summary_review_mode="auto", summary_review_model="reader", summary_review_expert="judge"
    )
    fail = False

    def slot(self, name):
        return SimpleNamespace(model="writer")

    def is_available(self, name):
        return True

    async def chat(self, *args, **kwargs):
        return ChatResult(
            text=json.dumps({"episode": {"title": "看展", "summary": "已经去过展览。"}}), model="writer"
        )

    async def review_summary(self, messages, model):
        payload = json.loads(messages[-1]["content"])
        if self.fail:
            raise TimeoutError()
        if isinstance(payload, list):
            ids = [r["id"] for r in payload]
            if "items" in messages[0]["content"]:
                data = dict(
                    title="取消看展",
                    items=[
                        dict(text="他原打算看展，后来取消了。", ids=ids),
                        dict(text="花了八十元。", ids=[ids[0]]),
                    ],
                    unclear=False,
                )
            else:
                data = dict(segments=[ids], evidence=[dict(id=ids[0], quote="打算看展", certain=False)])
        elif "items" in payload:
            data = dict(keep=[0], titleOk=True, unclear=True)
        else:
            data = dict(decision="uncertain")
        return ChatResult(text=json.dumps(data), model=model)


async def setup(store, profile, state):
    async def embed(texts):
        return [[0.2, 0.3] if "待核" in x else [0.9, 0.1] for x in texts]

    clock = Clock("Asia/Shanghai", time(0), time(8))
    worker = Consolidator(
        store=store, profile=profile, state=state, models=Models(), clock=clock, embedder=embed
    )
    store.add_message("local", "user", "我打算看展。")
    store.add_message("local", "assistant", "好。")
    store.add_message("local", "user", "取消了，我没买票。")
    report = await worker.consolidate_pending(force=True)
    assert report.ok, report.error
    stack = SimpleNamespace(
        clock=clock, consolidator=worker, store=store, db=store.db, world_id=store.world_id
    )
    return stack, report.episode_id


async def test_recover_and_undo(store, profile, state):
    stack, eid = await setup(store, profile, state)
    before = o.row_for(stack, eid)
    assert "取消" in before["summary"] and "已经去过" not in before["summary"]
    result = await o.prepare(stack, eid, [])
    assert o.apply(stack, result, "batch") == "fuzzy"
    after = o.row_for(stack, eid)
    assert before["embedding"] != after["embedding"] and "八十" not in after["summary"]
    assert not profile.claims() and not store.db.scalar("select count(*) from facts")
    recall = await Retriever(store, profile, state).retrieve("看展", relevant=True, track_usage=False)
    assert any("取消" in item.text and "已经去过" not in item.text for item in recall.episodes)
    with pytest.raises(o.Changed):
        o.apply(stack, result, "batch")
    assert o.undo(stack, run="batch") == 1
    row = o.row_for(stack, eid)
    for k in ("title", "summary", "thoughts", "embedding", "raw_archive_ref", "importance"):
        assert before[k] == row[k]
    assert not o.candidates(stack)


@pytest.mark.parametrize("case", ["manual", "pin", "policy", "before_undo", "original"])
async def test_stale(store, profile, state, case):
    stack, eid = await setup(store, profile, state)
    stack.consolidator.models.settings = SimpleNamespace(**vars(Models.settings))
    result = await o.prepare(stack, eid, [])
    if case == "pin":
        store.db.execute("update episodes set pinned=1 where id=?", (eid,))
    elif case == "policy":
        stack.consolidator.models.settings.summary_review_mode = "off"
    elif case == "original":
        store.db.execute("update messages set content='修改'")
    else:
        if case == "before_undo":
            o.apply(stack, result, "batch")
        store.update_episode(eid, summary="人工编辑")
    with pytest.raises(o.Changed):
        if case == "before_undo":
            o.undo(stack, run="batch")
        else:
            o.apply(stack, result, "batch")


async def test_retry(store, profile, state):
    stack, eid = await setup(store, profile, state)
    assert await o.tick(stack) == "暂停"
    opts = dict(enabled=True, limit=2, nightOnly=False)
    o.configure(stack, opts)
    assert await o.tick(stack, lambda: False) == "暂停"
    stack.consolidator.models.fail = True
    assert await o.tick(stack) == "整理暂缓"
    assert o.overview(stack)["queue"] == 1 and await o.tick(stack) == "稍后接续"
    o.configure(stack, opts, retry=True)
    stack.consolidator.models.fail = False
    assert await o.tick(stack) == "已整理一条"
    assert not o.candidates(stack)
    assert o.row_for(stack, eid)["review_status"] == "fuzzy"
