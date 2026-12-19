"""用户任务的行为回归：真实服务/路由，虚构数据，不使用线上模型或 QQ。"""
from __future__ import annotations

import gzip
import json
from datetime import datetime, timedelta
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.admin.api import get_context
from app.admin.packets_api import router
from app.config import LLMSlot, Settings
from app.life.plan_lifecycle import apply_user_update, blocks_stale_plan, history, reminder_is_pending, undo
from app.life.plans import add_plan, add_reminder, due_checks, due_reminders, list_plans, update_plan
from app.llm.client import LLMClient, LLMError
from app.llm.finalize import finalize_reply, voice_script
from app.llm.output import CharacterReply
from app.memory.store import MemoryStore


@pytest.fixture
def packet_client(db, tmp_path):
    def stack(world):
        return SimpleNamespace(db=db, world_id=world, store=MemoryStore(db, world), for_world=stack)
    context = SimpleNamespace(memory=stack("a"), settings=SimpleNamespace(data_dir=tmp_path, admin_token=""))
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_context] = lambda: context
    with TestClient(app) as client:
        yield client


def test_packet_all_read_write_paths_are_scoped(packet_client, db):
    a = MemoryStore(db, "a").add_episode(day="2026-11-02", time_of_day="晚上", title="A", summary="A")
    b = MemoryStore(db, "b").add_episode(day="2026-11-02", time_of_day="晚上", title="B", summary="B")
    db.execute("UPDATE episodes SET time_next_id=? WHERE id=?", (b, a))
    assert packet_client.get(f"/api/memory/packets/{a}?world=a").json()["neighbours"] == []
    for suffix in ("", "/archive"):
        assert packet_client.get(f"/api/memory/packets/{b}{suffix}?world=a").status_code == 404
    assert packet_client.post(f"/api/memory/packets/{b}/pin?world=a", json={"pinned": True}).status_code == 404
    assert packet_client.patch(f"/api/memory/packets/{b}?world=a", json={"title": "wrong"}).status_code == 404
    assert db.scalar("SELECT pinned FROM episodes WHERE id=?", (b,)) == 0
    assert packet_client.post(f"/api/memory/packets/{b}/pin?world=b", json={"pinned": True}).status_code == 400
    assert packet_client.post(f"/api/memory/packets/{a}/pin?world=a", json={"pinned": True}).status_code == 200
    assert db.scalar("SELECT pinned FROM episodes WHERE id=?", (a,)) == 1
    assert db.scalar("SELECT pinned FROM episodes WHERE id=?", (b,)) == 0


def test_archive_paging_and_missing_file_are_distinct(packet_client, db, tmp_path):
    ref = "archives/test.jsonl.gz"
    path = tmp_path / ref
    path.parent.mkdir()
    path.write_bytes(gzip.compress("\n".join(json.dumps({"content": str(i)}) for i in range(65)).encode()))
    pid = MemoryStore(db, "a").add_episode(day="2026-11-02", time_of_day="晚上", title="test", summary="test",
                                         raw_archive_ref=ref)
    data = packet_client.get(f"/api/memory/packets/{pid}/archive?world=a&offset=40&limit=20").json()
    assert data["total"] == 65 and data["items"][0]["content"] == "40"
    path.unlink()
    assert packet_client.get(f"/api/memory/packets/{pid}/archive?world=a").status_code == 503


def test_reference_index_snapshot_survives_updates_and_covers_old_packets(packet_client, db):
    store = MemoryStore(db, "a")
    ids = [store.add_episode(day="2026-11-02", time_of_day="晚上", title=str(i), summary=str(i)) for i in range(85)]
    db.execute("UPDATE episodes SET injected_count=100 WHERE id=?", (ids[0],))
    latest = packet_client.get('/api/memory/packets/index?world=a').json()["ids"]
    assert latest[0] == ids[-1]
    snapshot = packet_client.get('/api/memory/packets/index?world=a&sort_by=reference').json()["ids"]
    assert snapshot[0] == ids[0] and len(snapshot) == 85
    db.execute("UPDATE episodes SET injected_count=999 WHERE id=?", (snapshot[-1],))
    pages = []
    for offset in range(0, 85, 50):
        data = packet_client.get('/api/memory/packets', params={"world": "a", "ids": ','.join(map(str, snapshot[offset:offset+50]))}).json()
        pages.extend(item["id"] for item in data["items"])
    assert pages == snapshot and len(set(pages)) == 85
    assert packet_client.get('/api/memory/packets/index?world=a&sort_by=invalid').status_code == 422


def test_completion_is_immediate_scoped_and_idempotent(db):
    now = datetime(2026, 11, 2, 20)
    a = add_plan(db, "a", "学Revit", due_at=now - timedelta(days=1))
    b = add_plan(db, "a", "晚上再看Revit", due_at=now - timedelta(days=1))
    other = add_plan(db, "b", "学Revit", due_at=now - timedelta(days=1))
    rid = add_reminder(db, "a", "private:1", now, "复习", plan_id=a)
    independent = add_reminder(db, "a", "private:1", now, "独立提醒")
    hint = apply_user_update(db, "a", "Revit已经比赛结束啦，不用复习啦", source_ref="fixture:1", now=now)
    assert "已按用户原话" in hint
    assert {p.id: p.status for p in list_plans(db, "a", include_done=True)} == {a: "done", b: "done"}
    assert list_plans(db, "b")[0].id == other
    assert not due_checks(db, "a", now=now)
    assert not reminder_is_pending(db, rid)
    assert [r.id for r in due_reminders(db, now=now)] == [independent]
    apply_user_update(db, "a", "Revit已经比赛结束啦，不用复习啦", source_ref="fixture:1", now=now)
    assert len(history(db, "a", a)) == 1
    assert add_plan(db, "a", "学revit") == a  # 重读旧摘要不能复活。


@pytest.mark.parametrize("text", ["如果Revit完成了再说", "Revit还没完成呢", "他说Revit已经完成了", "Revit已经完成了吗？",
                                  "Revit明天比赛结束", "Revit比赛结束后再说", "Revit明天再学，游戏已经结束了"])
def test_uncertain_statement_does_not_complete(db, text):
    pid = add_plan(db, "a", "学Revit")
    apply_user_update(db, "a", text, source_ref="fixture")
    assert list_plans(db, "a")[0].id == pid


def test_old_completion_does_not_close_new_round(db):
    pid = add_plan(db, "a", "学Revit", now=datetime(2026, 11, 3))
    apply_user_update(db, "a", "Revit已经完成了", source_ref="message:1", now=datetime(2026, 11, 2))
    assert list_plans(db, "a")[0].id == pid


def test_finished_study_does_not_block_new_project(db):
    pid = add_plan(db, "a", "学Revit")
    update_plan(db, pid, status="done")
    assert blocks_stale_plan(db, "a", "学习revit")
    assert not blocks_stale_plan(db, "a", "开发Revit插件")


def test_specific_subtask_completion_does_not_close_study(db):
    study = add_plan(db, "a", "学Revit")
    project = add_plan(db, "a", "开发Revit插件")
    apply_user_update(db, "a", "Revit插件已经完成了", source_ref="fixture")
    statuses = {p.id: p.status for p in list_plans(db, "a", include_done=True)}
    assert statuses == {study: "active", project: "done"}


def test_finished_project_does_not_finish_unrelated_or_lifelong_goal(db):
    done = add_plan(db, "a", "学Revit")
    book = add_plan(db, "a", "看小说")
    long = add_plan(db, "a", "长期学习Revit")
    apply_user_update(db, "a", "Revit比赛结束了，晚上看小说", source_ref="fixture")
    statuses = {p.id: p.status for p in list_plans(db, "a", include_done=True)}
    assert statuses == {done: "done", book: "active", long: "active"}


def test_undo_preserves_newer_changes_and_restores_linked_reminder(db):
    pid = add_plan(db, "a", "学Revit")
    rid = add_reminder(db, "a", "private:1", datetime(2026, 11, 3), "复习", plan_id=pid)
    update_plan(db, pid, status="done")
    assert not reminder_is_pending(db, rid)
    with pytest.raises(ValueError):
        undo(db, "a", pid, 0)
    assert undo(db, "a", pid, 1)
    assert reminder_is_pending(db, rid)
    assert list_plans(db, "a")[0].revision == 2


def test_stop_reminders_does_not_claim_goal_finished(db):
    pid = add_plan(db, "a", "学Revit", due_at=datetime(2026, 11, 1))
    apply_user_update(db, "a", "不要再提醒Revit", source_ref="fixture")
    plan = list_plans(db, "a")[0]
    assert plan.id == pid and plan.status == "active" and not plan.check_enabled
    assert not due_checks(db, "a", now=datetime(2026, 11, 2))


def test_silent_new_action_survives_final_dedup():
    result = finalize_reply(CharacterReply(text="……", action="（垂下眼，指尖停住）"), ["……"], limit=2)
    assert not result.fallback
    assert result.reply.action == "垂下眼，指尖停住" and result.reply.text == "……"
    assert not voice_script(result.reply)


def test_short_acknowledgement_does_not_turn_into_ellipsis():
    result = finalize_reply(CharacterReply(text="嗯。"), ["嗯。"], limit=2)
    assert not result.fallback and result.reply.text == "嗯。"


async def test_natural_silence_does_not_force_a_contextual_action(tmp_path):
    from test_pipeline import _message, _pipeline

    pipeline, models, sender = _pipeline(tmp_path, ['{"text":"……"}'])
    await pipeline.handle(_message("刚才那句话，你怎么看？"))
    assert len(models.calls) == 1
    assert sender.sent[0][1] == "……"


async def test_failure_notice_is_not_character_memory_or_presentation(tmp_path):
    from test_pipeline import _message, _pipeline

    pipeline, _, sender = _pipeline(tmp_path, ["", ""])
    presentations = []
    pipeline.on_reply = lambda *args: presentations.append(args)
    await pipeline.handle(_message("在吗"))
    assert sender.sent[0][1] == "（沉默）......"
    assert not presentations
    assert all(m["role"] != "assistant" for m in pipeline.history.recent("private:100"))


class OfflineResponses:
    def __init__(self, responses):
        self.responses = list(responses)
        self.requests = []

    def __call__(self, request):
        self.requests.append(json.loads(request.content))
        status, data = self.responses.pop(0)
        return httpx.Response(status, json=data)


async def test_unrelated_400_does_not_silently_remove_thinking_effort():
    client = LLMClient()
    await client._client.aclose()
    offline = OfflineResponses([(400, {"error": "messages format invalid"})])
    async with httpx.AsyncClient(transport=httpx.MockTransport(offline)) as transport:
        client._client = transport
        with pytest.raises(LLMError):
            await client.chat(LLMSlot(base_url='https://offline.invalid', model='qwen-fixture', reasoning_effort='high'), [], retries=1)
    assert len(offline.requests) == 1


async def test_thinking_budget_and_usage_are_real_request_fields():
    settings = Settings(_env_file=None, llm_chat_model='qwen-fixture', llm_chat_reasoning_effort='high',
                        llm_chat_thinking_mode='on', llm_chat_thinking_budget=4096)
    client = LLMClient()
    await client._client.aclose()
    offline = OfflineResponses([(200, {
        "choices": [{"message": {"content": '{}'}, "finish_reason": 'stop'}],
        "usage": {"prompt_tokens": 12, "completion_tokens": 8,
                  "completion_tokens_details": {"reasoning_tokens": 6},
                  "prompt_tokens_details": {"cached_tokens": 4}},
    })])
    async with httpx.AsyncClient(transport=httpx.MockTransport(offline)) as transport:
        client._client = transport
        result = await client.chat(settings.llm_slot('chat'), [])
    request = offline.requests[0]
    assert request['enable_thinking'] is True and request['thinking_budget'] == 4096
    assert 'reasoning_effort' not in request
    assert result.reasoning_tokens == 6 and result.cached_prompt_tokens == 4
    assert result.completion_tokens == 8  # 不重复累计推理 Token。
    assert result.request_parameters['thinking_budget'] == 4096
