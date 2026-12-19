"""相处习惯的网页编辑、失败恢复及真实提示词接缝，全部使用临时库和假模型。"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from test_adaptation import _evidence, _payload
from test_pipeline import _message, _pipeline
from test_proactive import _planner

from app.admin.adaptation_api import router
from app.admin.api import get_context
from app.memory.adaptation import AdaptationStore
from app.memory.profile import ProfileStore
from app.memory.retrieval import RetrievalResult
from app.memory.stack import MemoryStack
from app.memory.state import StateStore
from app.proactive.planner import Decision


class ReviewModels:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []

    def is_available(self, name):
        return True

    async def chat(self, slot, messages, **kwargs):
        if "独立审核" in messages[0]["content"]:
            ids = [e["id"] for e in json.loads(messages[1]["content"])["episodes"]]
            return SimpleNamespace(text=json.dumps({"supports": ids,"recurring":True,"same_id": None}))
        self.calls.append(messages)
        value = self.responses.pop(0)
        return SimpleNamespace(text=value if isinstance(value, str) else json.dumps(value, ensure_ascii=False))


def test_manual_edit_undo_revision_and_original_sources(db, store, tmp_path):
    adaptation = AdaptationStore(db, "default")
    item = adaptation.create_manual(_payload([]), activate=True)
    assert item["origin"] == "manual"
    assert adaptation.listing(tmp_path)["items"][0]["effective"]
    changed = {**item, "behavior": "忙的时候安静陪着，等他主动开口。"}
    updated = adaptation.edit(item["id"], changed, expected_revision=1)
    assert "安静陪着" in adaptation.listing(tmp_path)["items"][0]["behavior"]
    assert updated["revision"] == 2
    with pytest.raises(ValueError, match="其他页面"):
        adaptation.edit(item["id"], changed, expected_revision=1)
    undone = adaptation.edit(item["id"], {}, undo=True, expected_revision=2)
    assert undone["behavior"] == item["behavior"]
    assert undone["status"] == "active"
    assert not adaptation.listing(tmp_path)["items"][0]["can_undo_edit"]
    assert store.db.scalar("SELECT COUNT(*) FROM episodes") == 0


def test_memory_edits_keep_verified_evidence(db, store, tmp_path):
    adaptation = AdaptationStore(db, "default")
    item = adaptation.add_candidate(_payload(_evidence(store, tmp_path)), data_dir=tmp_path)
    edited = adaptation.edit(item["id"], {**item, "behavior": "慢慢说出一点自己的困惑。"})
    assert edited["evidence"] == item["evidence"]
    assert edited["origin"] == "memory"
    adaptation.act(item["id"], "apply", data_dir=tmp_path)
    db.execute("UPDATE episodes SET world_id='other' WHERE id=?", (item["evidence"][0]["episode_id"],))
    view = adaptation.listing(tmp_path)["items"][0]
    assert not view["effective"] and view["inactive_reason"]
    assert view["status"] == "active"
    assert not any(i["effective"] for i in adaptation.listing(tmp_path)["items"])


def test_old_eight_slot_limit_removed(db, tmp_path):
    adaptation = AdaptationStore(db, "default")
    for i in range(12):
        adaptation.create_manual({**_payload([]), "behavior": f"第{i}项情境倾向。"}, activate=True)
    assert sum(i['effective'] for i in adaptation.listing(tmp_path)['items']) == 12


async def test_invalid_candidate_is_repaired_once_without_relaxing_evidence(db, store, tmp_path):
    payload = _payload(_evidence(store, tmp_path))
    invalid = {**payload, "reason": "很长" * 120}
    models = ReviewModels({"candidate": invalid}, {"candidate": payload})
    adaptation = AdaptationStore(db, "default")
    result = await adaptation.review(models, data_dir=tmp_path, auto_apply=False)
    assert result["status"] == "candidate"
    assert len(models.calls) == 2
    assert "形成依据需要1到200字" in models.calls[1][-1]["content"]
    assert not any(i["effective"] for i in adaptation.listing(tmp_path)["items"])
    assert not adaptation.listing(tmp_path)["last_error"]


async def test_failure_details_and_half_hour_retry(db, store, tmp_path):
    payload = _payload(_evidence(store, tmp_path))
    invalid = {**payload, "reason": ""}
    models = ReviewModels({"candidate": invalid}, {"candidate": invalid}, {"candidate": payload})
    adaptation = AdaptationStore(db, "default")
    now = datetime(2026, 10, 25, tzinfo=UTC)
    first = await adaptation.review(models, data_dir=tmp_path, now=now)
    assert first["status"] == "error"
    view = adaptation.listing(tmp_path)
    assert view["last_rejected"]["trigger"] == payload["trigger"]
    assert "形成依据" in view["last_error"]
    second = await adaptation.review(models, data_dir=tmp_path, now=now + timedelta(minutes=10))
    assert second["status"] == "skipped" and len(models.calls) == 2
    third = await adaptation.review(models, data_dir=tmp_path, auto_apply=False, now=now + timedelta(minutes=31))
    assert third["status"] == "candidate" and len(models.calls) == 3
    assert adaptation.snapshot()["last_success_epoch"] > 0
    assert not adaptation.listing(tmp_path)["last_error"]


async def test_missing_candidate_field_is_failure_not_success(db, store, tmp_path):
    _evidence(store, tmp_path)
    adaptation = AdaptationStore(db, "default")
    models = ReviewModels({"other": None}, {"other": None})
    assert (await adaptation.review(models, data_dir=tmp_path))["status"] == "error"
    assert adaptation.snapshot()["last_success_epoch"] == 0


async def test_freezing_in_flight_does_not_create_a_candidate(db, store, tmp_path):
    adaptation = AdaptationStore(db, "default")
    payload = _payload(_evidence(store, tmp_path))

    class FreezeModels(ReviewModels):
        async def chat(self, *args, **kwargs):
            adaptation.freeze(True)
            return await super().chat(*args, **kwargs)

    assert (await adaptation.review(FreezeModels({"candidate": payload}), data_dir=tmp_path))["status"] == "skipped"
    assert adaptation.snapshot()["items"] == []


def test_history_review_can_use_archived_original_memories(db, store, tmp_path):
    _evidence(store, tmp_path)
    db.execute("UPDATE episodes SET archived=1")
    adaptation = AdaptationStore(db, "default")
    assert not adaptation._material(tmp_path, history=False)
    material = adaptation._material(tmp_path, history=True)
    assert len(material) == 3
    assert len({item["day"] for item in material}) == 3


def test_web_create_edit_undo_stop_and_partition_isolation(db, tmp_path):
    context = SimpleNamespace(
        memory=SimpleNamespace(db=db, world_id="default", for_world=lambda world: SimpleNamespace(db=db, world_id=world)),
        settings=SimpleNamespace(data_dir=tmp_path, admin_token=""),
        clock=SimpleNamespace(now=lambda: datetime(2026, 10, 25, tzinfo=UTC)),
    )
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_context] = lambda: context
    with TestClient(app) as client:
        created = client.post("/api/memory/adaptation", json={**_payload([]), "activate": True})
        assert created.status_code == 200
        item = created.json()
        url = "/api/memory/adaptation/" + item["id"]
        changed = {**item, "behavior": "安静陪着，等他叫我。", "expected_revision": 1}
        assert client.put(url, json=changed).json()["revision"] == 2
        assert client.put(url, json=changed).status_code == 409
        assert client.put(url + "?world=other", json=changed).status_code == 400
        assert client.post(url + "/undo-edit", json={"expected_revision": 2}).json()["behavior"] == item["behavior"]
        assert client.get("/api/memory/adaptation").json()["items"][0]["effective"]
        assert client.post(url + "/action", json={"action": "revoke", "expected_revision": 3}).status_code == 200
        assert not client.get("/api/memory/adaptation").json()["items"][0]["effective"]


@pytest.mark.parametrize("engine", ["legacy", "compiled"])
async def test_habit_reaches_actual_dialog_model_and_revoke_removes_it(db, store, tmp_path, engine):
    pipeline, models, _ = _pipeline(tmp_path, ["[PASS]"] * 3)
    pipeline.settings.persona_engine = engine
    stack = MemoryStack(settings=pipeline.settings, clock=pipeline.clock, db=db, store=store,
                        profile=ProfileStore(db), state=StateStore(db), retriever=None, consolidator=None,
                        maintenance=None, backup=None, scheduler=None)
    stack.consolidator = SimpleNamespace(models=ReviewModels({"ids":[1]}))
    pipeline.memory = stack

    async def no_retrieval(*args, **kwargs):
        return ""

    pipeline._recall = no_retrieval
    adaptation = AdaptationStore(db, "default")
    item = adaptation.create_manual(_payload([]))
    for index, expected in enumerate([False, True, False]):
        if index == 1:
            adaptation.act(item["id"], "apply", data_dir=tmp_path)
        elif index == 2:
            adaptation.act(item["id"], "revoke", data_dir=tmp_path)
        message = _message("今天练琴哪里卡住了？")
        message.message_id += index
        await pipeline.handle(message)
        assert ("多讲一句卡住的部分" in models.calls[-1][0]["content"]) is expected


async def test_proactive_uses_same_habits(db, store, tmp_path):
    pipeline, _, _ = _pipeline(tmp_path, [])
    memory = MemoryStack(settings=pipeline.settings, clock=pipeline.clock, db=db, store=store,
                         profile=ProfileStore(db), state=StateStore(db), retriever=None, consolidator=None,
                         maintenance=None, backup=None, scheduler=None)
    planner, _ = _planner(memory, tmp_path)
    adaptation = AdaptationStore(memory.db, memory.world_id)
    adaptation.create_manual(_payload([]), activate=True)
    from app.life.timeline import decision
    from app.memory.habit_selection import choose
    memory.consolidator = SimpleNamespace(models=ReviewModels({"ids":[1]}))
    with decision(memory, pipeline.clock.now()):
        await choose(memory, '一起练琴', mode='主动联系')
        prompt = planner.build_prompt(Decision(True, intent="一起练琴"), RetrievalResult(), "练琴")
    assert "多讲一句卡住的部分" in prompt


async def test_habit_review_has_its_own_job_and_does_not_call_portrait(tmp_path, monkeypatch):
    from app.config import Settings
    from app.services import build

    context = build(Settings(_env_file=None, data_dir=tmp_path, log_level="WARNING"))
    calls = []

    async def review(self, models, **kwargs):
        calls.append(self.world_id)
        return {"status": "skipped", "reason": "材料不足"}

    monkeypatch.setattr(AdaptationStore, "review", review)
    try:
        assert any(job["name"] == "adaptation_review" for job in context.memory.scheduler.status())
        await context.memory._job_adaptation()
        assert "default" in calls
    finally:
        await context.llm_client.close()
        context.memory.db.close()
