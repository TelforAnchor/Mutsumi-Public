"""R43: factual evidence and character experience travel through different channels."""
import json
import sqlite3
from contextlib import closing
from types import SimpleNamespace
from uuid import uuid4

import pytest
from test_memory_consolidate import CONSOLIDATION_JSON, FakeModels, _consolidator, _seed
from test_recollection import CONVERSATION, NOW, episode, memory

from app.companion.recollection import recollect
from app.companion.runtime import execute
from app.memory import experience, gc
from app.memory.archive import verify_raw_archive
from app.memory.db import Database
from clients.sync.link import check_event
from clients.sync.replica import import_phone_history, project_mobile_snapshot

NOTE = "其实有些舍不得。"
SUMMARY = "我和他约好周六一起去快关门的书店。"


async def test_two_pass_boundaries(store, profile, state):
    reply = SimpleNamespace(inner_thought=NOTE)
    _seed(store)
    for status in ("failed", "unknown", "partial"):
        assert "character_impression" not in experience.delivered_metadata({"delivery_status": status}, reply)
    # Even injected or obsolete metadata is not evidence.
    store.add_message(CONVERSATION, "user", "他的话", meta={
        "delivery_status": "confirmed", "character_impression": "伪造的片段",
    })
    store.add_message(CONVERSATION, "assistant", "嗯", meta={
        "delivery_status": "unknown", "character_impression": "未经确认的片段",
    })
    store.add_message(CONVERSATION, "assistant", "一起去吧。",
                      meta=experience.delivered_metadata({"delivery_status": "confirmed"}, reply))
    payload = json.loads(CONSOLIDATION_JSON)
    payload["episode"].update(summary=SUMMARY, thoughts="不该保存的猜测")
    subject = json.dumps({"thoughts": "我完全不在意。", "sources": [1]})
    consolidator, models = _consolidator(store, profile, state, [json.dumps(payload), subject])
    result = await consolidator.consolidate_pending(force=True)
    assert result.ok and len(models.calls) == 2
    assert NOTE not in str(models.calls[0]) and "他的话" in str(models.calls[0])
    evidence = json.loads(models.calls[1][-1]["content"])
    assert evidence["经过"] == SUMMARY
    assert [n["note"] for n in evidence["当时记录"]] == [NOTE]
    assert "他的话" not in str(evidence)
    item = store.get_episode(result.episode_id)
    assert item.thoughts == NOTE and item.summary == SUMMARY
    raw = verify_raw_archive(store.db.path.parent, item.raw_archive_ref)
    assert raw and NOTE not in str(raw) and "character_impression" not in str(raw)


async def test_selection_cannot_reverse_negation_or_order():
    notes = [{"id": 13, "note": "希望我认错了。其实有些舍不得。"}, {"id": 15, "note": "我松了口气。"}]
    model = FakeModels([json.dumps({"thoughts": "希望没认错。", "sources": [3, 1, 1]})])
    assert await experience.compose(model, SUMMARY, notes) == "希望我认错了。我松了口气。"
    assert await experience.compose(FakeModels(['{"sources":[]}']), SUMMARY, notes) == ""


async def test_no_private_cues_no_second_call(store, profile, state):
    _seed(store)
    payload = json.loads(CONSOLIDATION_JSON)
    payload["episode"]["thoughts"] = "私自添写"
    consolidator, models = _consolidator(store, profile, state, [json.dumps(payload)])
    result = await consolidator.consolidate_pending(force=True)
    assert len(models.calls) == 1 and not store.get_episode(result.episode_id).thoughts


@pytest.mark.parametrize("value", [
    "not-json", "null", '{"thoughts":"他肯定会去","sources":[55]}',
    '{"thoughts":"花了42元","sources":[42]}', '{"thoughts":"我没说","sources":[true]}',
])
async def test_invalid_reflection_keeps_only_original(value):
    notes = [{"id": 42, "note": NOTE}]
    assert await experience.compose(FakeModels([value]), SUMMARY, notes) == NOTE
    assert await experience.compose(FakeModels([value]), SUMMARY, notes, retrospective=True) == ""


async def test_subject_timeout_still_saves_packet(store, profile, state):
    _seed(store)
    store.add_message(CONVERSATION, "assistant", "嗯。", meta={
        "delivery_status": "confirmed", "character_impression": NOTE})
    consolidator, models = _consolidator(store, profile, state, [CONSOLIDATION_JSON])
    chat = models.chat

    async def fail_second(*args, **kwargs):
        if models.calls:
            raise TimeoutError
        return await chat(*args, **kwargs)

    models.chat = fail_second
    report = await consolidator.consolidate_pending(force=True)
    assert report.ok and store.get_episode(report.episode_id).thoughts == NOTE
    assert not store.unconsolidated_messages()


async def test_compression_separate_and_labelled():
    models = FakeModels([json.dumps({"summary": SUMMARY}), json.dumps({"thoughts": NOTE, "sources": [42]})])
    group = [dict(id=42, title="约好去书店", summary=SUMMARY, created_at="2026-12-03", thoughts=NOTE)]
    result = await gc._ask_model(models, group)
    assert result["thoughts"] == NOTE and NOTE not in str(models.calls[0])
    assert not experience.feeling_line(NOTE, "那天你怎么想的", compressed=True)
    assert "合并时的回想" in experience.feeling_line(NOTE, "现在回头看呢", compressed=True)


async def test_anchor_visibility_and_edit(db, store, profile, state):
    stack = memory(db, store, profile, state)
    eid = episode(store, day="2026-12-05", title="旧书店", summary=SUMMARY, embedding=[.5, .7])
    before = db.scalar("SELECT embedding FROM episodes WHERE id=?", (eid,))
    store.update_episode(eid, thoughts=NOTE, summary=SUMMARY)
    assert before and db.scalar("SELECT embedding FROM episodes WHERE id=?", (eid,)) == before
    opts = dict(stack=stack, now=NOW, conversation=CONVERSATION)
    for q, include in [("你当时怎么想的？", True), ("那场花了多少钱？", False)]:
        found = await recollect(query=q, anchors=[eid], **opts)
        assert found.anchor_ids == [eid]
        assert (NOTE in found.prompt()) == include
        details = await execute("read_memory", {"kind": "episode", "id": eid}, source_text=q,
                                memory_refs={("episode", eid)}, source="test", **opts)
        assert "thoughts" not in details
        assert (NOTE in details.get("subjective_impression", "")) == include
    book = episode(store, day="2026-12-05", title="蓝色图册", summary="他问我要不要一起挑图册。", thoughts="我很期待。")
    for text, feeling in [("那本图册多少钱？", False), ("那本图册你喜欢吗？", True)]:
        found = await recollect(query=text, anchors=[eid, book], **opts)
        assert found.anchor_ids == [book] and NOTE not in found.prompt()
        assert ("我很期待。" in found.prompt()) == feeling
    assert not experience.feeling_followup("你对下周的旅行怎么想的？")


def test_phone_sidecar_is_idempotent_and_never_in_history(tmp_path):
    (tmp_path / "owner-binding.json").write_text('{"world_id":"default","peer_id":42}', encoding="utf-8")
    body = {"role": "assistant", "presence": "together", "text": "一起去吧。", "at": 1796659200}
    event = {"id": f"reply-{uuid4()}", "body": body, "state": "done", "character_impression": NOTE}
    check_event(event, completed=True)
    with closing(Database(tmp_path / "mutsumi.db")) as db, closing(sqlite3.connect(":memory:")) as snapshot:
        import_phone_history(tmp_path, [event])
        import_phone_history(tmp_path, [event])
        assert db.scalar("SELECT COUNT(*) FROM messages") == 1
        assert NOTE not in str(body)
        with closing(sqlite3.connect(tmp_path / "mutsumi.db")) as src:
            src.backup(snapshot)
        project_mobile_snapshot(snapshot)
        projected = json.loads(snapshot.execute("SELECT meta_json FROM messages").fetchone()[0])
        assert "character_impression" not in projected and projected["scene"] == "together"
        assert json.loads(db.scalar("SELECT meta_json FROM messages"))["character_impression"] == NOTE
