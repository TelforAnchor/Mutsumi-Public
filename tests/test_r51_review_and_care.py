"""Independent adjudication, later corrections and new evidence after a check-in."""
import json
from datetime import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException
from test_r40_working_memory_and_tom import T, W, add
from test_r50_summary_review import BATCH, NEW, OLD, PAYLOAD, Models

from app.admin.packets_api import packet_detail, recent_reviews, unlink_review
from app.config import Settings
from app.core.clock import Clock
from app.llm.client import ChatResult
from app.llm.registry import ModelRegistry
from app.memory import compiler as care
from app.memory.consolidate import Consolidator
from app.memory.summary_review import examine, with_clarification


class Reviewers(Models):
    def __init__(self):
        super().__init__()
        self.settings.summary_review_expert = "expert"
        self.settings.summary_review_later = True
        self.final = dict(self.check)
        self.sent = []

    async def review_summary(self, messages, model):
        self.sent.append((model, json.loads(messages[-1]["content"])))
        if model != "expert":
            body = self.sent[-1][1]
            if isinstance(body, list):
                return ChatResult(text=json.dumps(self.evidence), model=model)
            assert "summary" in body and "messages" in body
            return ChatResult(text=json.dumps(self.check), model=model)
        if self.final is None:
            raise TimeoutError()
        return ChatResult(text=json.dumps(self.final), model=model, completion_tokens=50)


@pytest.mark.parametrize("case", ["ok", "different", "failed", "disabled", "alias", "ordinary", "important"])
async def test_review_gate(case):
    models = Reviewers()
    payload = dict(PAYLOAD)
    if case == "different":
        models.final = {"decision": "match"}
    if case == "failed":
        models.final = None
    if case == "disabled":
        models.settings.summary_review_expert = ""
    if case == "alias":
        models.settings.summary_review_expert = "judge-latest"
    if case in ("ordinary", "important"):
        models.check = models.final = {"decision": "match"}
        payload["episode"] = dict(PAYLOAD["episode"], importance=.85 if case == "important" else .3)
    out = await examine(models, BATCH, OLD, payload)
    if case in ("ok", "disabled"):
        assert out["status"] == "applied" and out["after"] == NEW
    elif case in ("ordinary", "important"):
        assert out["status"] == "matched"
    else:
        assert out["status"] == "pending"
    expert = case not in ("disabled", "alias", "ordinary")
    assert len(models.sent) == len(out["calls"]) == (3 if expert else 2)
    if expert:
        assert models.sent[-1][0] == "expert"
        assert "decision" not in models.sent[-1][1] and "new" not in models.sent[-1][1]
        assert out["calls"][-1]["ok"] == (case != "failed")


async def test_independent_limits(tmp_path):
    settings = Settings(_env_file=None, data_dir=tmp_path, llm_chat_api_key="test",
                        summary_review_expert="qwen4-max", summary_review_max_tokens=8192)
    client = SimpleNamespace(chat=AsyncMock(return_value=ChatResult(text="{}")))
    registry = ModelRegistry(settings, client)
    for model, limit in [("deepseek-v4.1-flash-1214", 8192), ("qwen4-max", 4096)]:
        await registry.review_summary([], model)
        args, kwargs = client.chat.call_args
        assert args[0].model == model and args[0].thinking_budget is None
        assert kwargs["timeout"] == 90 and kwargs["max_tokens"] == limit and not kwargs["retries"]


@pytest.mark.parametrize("case", ["linked", "disagree", "voice", "pin", "edited", "suggest", "ambiguous"])
async def test_later_correction(store, profile, state, case):
    models = Reviewers()
    worker = Consolidator(store=store, profile=profile, state=state, models=models,
                          clock=Clock("Asia/Shanghai", time(0, 30), time(7, 30)))
    stack = SimpleNamespace(world_id=store.world_id, store=store, db=store.db, consolidator=worker)
    context = SimpleNamespace(memory=stack)
    models.settings.summary_review_mode = "off"
    for _ in range(2 if case == "ambiguous" else 1):
        store.add_message("unit", "user", "昨天我买了三支铅笔。")
        store.add_message("unit", "assistant", "嗯。")
        parent = (await worker.consolidate_pending(force=True)).episode_id
    if case == "pin":
        store.db.execute("UPDATE episodes SET pinned=1 WHERE id=?", (parent,))
    models.settings.summary_review_mode = "suggest" if case == "suggest" else "auto"
    quote = "铅笔我说错了，不是三支，是两支。"
    mid = store.add_message("unit", "user", quote, meta={"actual_channel": "voice" if case == "voice" else "text"})
    other = store.add_message("unit", "assistant", "嗯。")
    correction = dict(id=mid, subject="铅笔", old="三支", new="两支")
    models.evidence = dict(segments=[[mid, other]], evidence=[dict(id=mid, quote=quote, certain=True)],
                           later=dict(correction, quote=quote))
    models.check = dict(decision="uncertain")
    models.final = dict(decision="uncertain", clarification=dict(correction, priorId=71 if case == "disagree" else 1))
    models.chat = AsyncMock(return_value=ChatResult(text=json.dumps({"episode": {"summary": "他更正了数量。"}}), model="writer"))
    result = await worker.consolidate_pending(force=True)
    assert result.ok, result.error
    current = (await packet_detail(context, parent, ""))["clarification"]
    assert store.get_episode(parent).summary == OLD
    if case not in ("linked", "edited"):
        assert not current
        return
    assert current
    assert current["note"] == quote
    material = with_clarification(store.db, store.world_id, parent, OLD)
    assert material.index(quote) < material.index(OLD)
    usage = (await recent_reviews(context, offset=0))["usage"]
    assert usage["expert"]["output"] == 50
    if case == "edited":
        store.update_episode(parent, summary="手工编辑")
    else:
        await unlink_review(context, result.episode_id)
        with pytest.raises(HTTPException):
            await unlink_review(context, result.episode_id)
    assert (await packet_detail(context, parent, ""))["clarification"] is None


@pytest.mark.parametrize("case", ["progress", "repeat", "disabled", "resolved", "rejected"])
async def test_concern_only_resumes_with_new_evidence(db, case):
    add(db, "论文有点烦")
    await care.compile_card(db, W, now=T)
    first = care.contact_material(db, W, T)
    assert care.mark_concern_mentioned(db, W, first["id"], T)
    if case in ("resolved", "rejected"):
        care.close_concern(db, W, first["id"], case, T + 1)
    add(db, "论文还是有点烦" if case == "repeat" else "论文又要重写，我很担心", T + 3600)
    await care.compile_card(db, W, now=T + 3700, continue_care=case != "disabled")
    assert not care.contact_material(db, W, T + 3701)
    future = care.contact_material(db, W, T + 2 * care.DAY)
    if case == "progress":
        assert future and future["id"] != first["id"] and "重写" in future["quote"]
        assert care.mark_concern_mentioned(db, W, future["id"], T + 2 * care.DAY)
        assert not care.contact_material(db, W, T + 3 * care.DAY)
    else:
        assert not future
