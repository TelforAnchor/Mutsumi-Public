"""隔离的新增包、独立核验及召回路径回归。"""

import json
from datetime import datetime, time
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.admin.packets_api import packet_detail, recent_reviews, undo_review
from app.companion import runtime
from app.companion.recollection import Recollection
from app.core.clock import Clock
from app.llm.client import ChatResult
from app.memory.archive import verify_raw_archive
from app.memory.consolidate import Consolidator
from app.memory.store import StoredMessage
from app.memory.summary_review import examine

OLD = "他说他买了三支铅笔。"
NEW = "他说他买了两支铅笔。"
QUOTE = "我买了两支铅笔。"
PAYLOAD = {"_writer": "writer", "episode": {"title": "买文具", "summary": OLD}}
BATCH = [StoredMessage(i, r, t, "", "2026-01-01T12:00:00", 0)
         for i, r, t in [(1, "user", QUOTE), (2, "assistant", "嗯。")]]


class Models:
    def __init__(self):
        self.settings = SimpleNamespace(summary_review_mode="auto", summary_review_model="judge")
        self.evidence = {"segments": [[1], [2]], "evidence": [{"id": 1, "quote": QUOTE, "certain": True}]}
        self.check = {"decision": "correct", "id": 1, "quote": QUOTE, "old": "三支", "new": "两支"}
        self.calls = 0

    def slot(self, name):
        return SimpleNamespace(model="writer")

    def is_available(self, name):
        return True

    async def chat(self, *args, **kwargs):
        return ChatResult(text=json.dumps(PAYLOAD), model="writer")

    async def review_summary(self, messages, model):
        self.calls += 1
        if self.calls == 1:
            assert OLD not in messages[-1]["content"]
            return ChatResult(text=json.dumps(self.evidence), model=model)
        assert OLD in messages[-1]["content"]
        return ChatResult(text=json.dumps(self.check), model=model)


@pytest.mark.parametrize("case", ["same", "alias", "unknown", "missing", "gap", "duplicate", "source", "fabricated",
                                   "voice", "mismatch", "conflict", "locked", "off", "suggest", "ok"])
async def test_independent_review(case):
    models = Models()
    batch = [StoredMessage(m.id, m.role, m.content, m.name, m.iso, m.epoch) for m in BATCH]
    payload = dict(PAYLOAD)
    if case == "unknown":
        del payload["_writer"]
    if case == "same":
        models.settings.summary_review_model = "writer"
    if case == "alias":
        models.settings.summary_review_model = "writer-latest"
    if case == "missing":
        models.settings.summary_review_model = ""
    if case in ("off", "suggest"):
        models.settings.summary_review_mode = case
    if case == "gap":
        models.evidence["segments"] = [[1]]
    if case == "duplicate":
        models.evidence["segments"] = [[1], [1, 2]]
    if case == "source":
        models.check["id"] = 2
    if case == "fabricated":
        models.check["new"] = "五支"
    if case == "voice":
        batch[0].delivery["actual_channel"] = "voice"
    if case == "mismatch":
        models.evidence["evidence"][0]["quote"] = "我买了三支铅笔。"
    if case == "conflict":
        batch[1].content = "你买了三支。"
    if case == "locked":
        payload["episode"] = dict(PAYLOAD["episode"], title="三支铅笔")
    result = await examine(models, batch, OLD, payload)
    if case == "off":
        assert result is None
    elif case in ("ok", "suggest"):
        assert result["status"] == ("applied" if case == "ok" else "suggested")
        assert result["after"] == NEW
    else:
        assert result["status"] == "pending"
    if case in ("off", "same", "alias", "missing"):
        assert not models.calls


@pytest.mark.parametrize("protect", ["", "manual", "pin"])
async def test_packet_with_version_and_safe_undo(store, profile, state, protect):
    for m in BATCH:
        store.add_message("private:1", m.role, m.content)
    models = Models()
    vectors = []

    async def embed(texts):
        vectors.extend(texts)
        return [[1., .5] for _ in texts]

    worker = Consolidator(store=store, profile=profile, state=state, models=models,
                          clock=Clock("Asia/Shanghai", time(0, 30), time(7, 30)), embedder=embed)
    report = await worker.consolidate_pending(force=True)
    assert report.ok, report.error
    eid = report.episode_id
    stack = SimpleNamespace(world_id=store.world_id, store=store, db=store.db, consolidator=worker)
    context = SimpleNamespace(memory=stack)
    packet = await packet_detail(context, eid, "")
    assert packet["summary"] == NEW and packet["review"]["before"] == OLD
    assert NEW in vectors[0] and OLD not in vectors[0]
    assert (await recent_reviews(context, offset=0))["items"][0]["status"] == "applied"
    raw = verify_raw_archive(store.db.path.parent, packet["rawArchiveRef"])
    assert raw[0]["content"] == QUOTE
    if protect == "manual":
        store.update_episode(eid, summary="手动核对过了")
    elif protect == "pin":
        store.db.execute("UPDATE episodes SET pinned=1 WHERE id=?", (eid,))
    else:
        assert (await undo_review(context, eid))["embeddingReady"]
        assert OLD in vectors[-1] and store.get_episode(eid).summary == OLD
        assert (await packet_detail(context, eid, ""))["review"]["status"] == "reverted"
    with pytest.raises(HTTPException) as error:
        await undo_review(context, eid)
    assert error.value.status_code == 409
    assert verify_raw_archive(store.db.path.parent, packet["rawArchiveRef"]) == raw
    assert await worker.consolidate_pending(force=True) is None


async def test_repeat_search_leaves_reference_available(monkeypatch):
    async def recall(*args, **kwargs):
        return Recollection("explicit", entries=[{"kind": "episode", "id": 7, "text": "过去"}])
    monkeypatch.setattr(runtime, "recollect", recall)
    refs = {("episode", 7)}
    stack = SimpleNamespace(settings=SimpleNamespace(companion_memory_mode="hybrid"), retriever=True)
    output = await runtime.execute("recall", {"query": "文具"}, stack=stack, conversation="unit",
                                   source="chat", source_text="再想想", now=datetime.now(), memory_refs=refs)
    assert output["content"] == [] and output["already_in_context"] == output["refs"]
    assert ("episode", 7) in refs


async def test_confirmed_knowledge_can_skip_story_but_not_history(monkeypatch):
    from app.companion.recollection import recollect
    from app.memory.retrieval import RetrievalResult

    claim = SimpleNamespace(category="stable", text="他习惯用蓝黑墨水", id=71, slot_key="墨水偏好",
                            dispute_score=0, status="confirmed")
    searches = []

    async def recall(query, **kwargs):
        searches.append(query)
        return RetrievalResult()

    stack = SimpleNamespace(profile=SimpleNamespace(claims=lambda **kw: [claim]), recall=recall)
    now = datetime.now()
    result = await recollect(stack, "蓝黑墨水", now=now, conversation="")
    assert not searches and result.mode == "known" and result.diagnostic()["claim_ids"] == [71]
    await recollect(stack, "还记得那次蓝黑墨水吗", now=now, conversation="")
    assert searches
    claim.dispute_score = 1
    assert (await recollect(stack, "蓝黑墨水", now=now, conversation="")).mode != "known"


async def test_pinned_episode_needs_a_cue(store, profile, state):
    from app.memory.retrieval import Retriever
    retriever = Retriever(store, profile, state)
    store.add_episode(day="2026-01-01", time_of_day="下午", title="颜料", summary="画了花瓶", pinned=True)
    assert not (await retriever.retrieve("番茄面")).episodes
    assert (await retriever.retrieve("花瓶")).episodes


async def test_monthly_outing_prefers_visit_and_keeps_plans_queryable(store, db, profile, state):
    from test_recollection import CONVERSATION, NOW, episode, memory

    from app.companion.recollection import recollect

    stack = memory(db, store, profile, state)
    plan = episode(store, day="2026-11-02", title="约定去展览馆", summary="我们约好下周去展览馆。", pinned=True)
    visit = episode(store, day="2026-11-09", title="展览馆看陶瓷", summary="他拍了展览馆的花瓶照片。")
    found = await recollect(stack, "上个月去展览馆的事还记得吗", now=NOW, conversation=CONVERSATION)
    assert found.anchor_ids == [visit] and "下周" not in found.prompt()
    past = await recollect(stack, "上个月约定去展览馆", now=NOW, conversation=CONVERSATION, deliberate=True)
    assert plan in {entry["id"] for entry in past.entries}


@pytest.mark.parametrize("q", ["午饭吃什么", "好呀"])
async def test_no_old_meal_in_compact_chat(store, profile, state, q):
    from app.memory.retrieval import Retriever
    store.add_episode(day="2026-01-01", time_of_day="中午", title="午饭吃什么", summary="好呀，来点番茄。", pinned=True)
    assert not (await Retriever(store, profile, state).retrieve(q, compact=True)).episodes
