import hashlib
import json
from contextlib import closing
from datetime import datetime, time
from types import SimpleNamespace
from unittest.mock import AsyncMock
from urllib.parse import urlencode
from uuid import uuid4

import pytest

from app.companion.delivery import send
from app.config import Settings
from app.core.clock import Clock
from app.core.ratelimit import DailyBudget
from app.llm.client import ChatResult
from app.llm.finalize import finalize_reply
from app.llm.output import CharacterReply, format_together_text, split_action_and_speech
from app.memory.consolidate import Consolidator, select_consolidation_segment
from app.memory.db import Database
from app.memory.store import StoredMessage
from app.qq.sender import Recipient, Sender
from clients.sync.host import HostedChannels
from clients.sync.link import Link, check_event
from scripts.local_edge_worker import PinnedClient, PinnedHTTPSConnection

NOW = datetime.fromisoformat("2026-12-06T10:00:00+08:00")
CUE = {"action": "点了点头", "emotion": "happy", "mood": "开心"}
REACTION = {"emotion": "happy", "gesture": "nod"}


@pytest.mark.parametrize(("text", "action", "expected_action", "expected_speech"), [
    ("（点了点头）嗯。\n\n \n\n我在。", "(点了点头)", "点了点头", "嗯。\n\n我在。"),
    ("(放下杯子)\n（抬头）来了。", "", "放下杯子；抬头", "来了。"),
    ("等我一下。（她转身拿伞）", "", "她转身拿伞", "等我一下。"),
    ("明天见（周一）！", "", "", "明天见（周一）！"),
    ("（（轻轻点头））", "", "轻轻点头", ""),
    ("", "(点头)（点头）", "点头", ""),
    ("   ", "", "", ""),
])
def test_split_and_format(text, action, expected_action, expected_speech):
    assert split_action_and_speech(text, action) == (expected_action, expected_speech)
    expected = "\n".join(part for part in (f"（{expected_action}）" if expected_action else "", expected_speech)
                         if part)
    assert format_together_text(text, action) == expected
    assert format_together_text(text, expected_action) == expected
    assert format_together_text(expected) == expected


@pytest.fixture
def link(tmp_path):
    server = Link(tmp_path / "client-pair", tmp_path, host="127.0.0.1", port=0)
    try:
        yield server
    finally:
        server.close()


@pytest.fixture
def hosted(link, db, tmp_path, monkeypatch):
    settings = Settings(_env_file=None, data_dir=tmp_path, client_channel_enabled=True,
                        qq_channel_enabled=True)
    qq = SimpleNamespace(send_private_msg=AsyncMock(return_value=123))
    sender = Sender(qq, settings, DailyBudget(tmp_path / "budget.json", 100), db)
    monkeypatch.setattr(sender, "_typing_delay", lambda _: 0)
    memory = SimpleNamespace(db=db, settings=settings, world_id="default", scheduler=SimpleNamespace())
    ctx = SimpleNamespace(settings=settings, sender=sender, client=qq, memory=memory, weather=None, moments=None)
    return HostedChannels(ctx, link)


async def send_reply(hosted, reply, **kwargs):
    ctx = hosted.ctx
    return await send(sender=ctx.sender, recipient=Recipient(user_id=42), reply=reply,
                      stack=ctx.memory, settings=ctx.settings, now=NOW, **kwargs)


@pytest.mark.parametrize(("scene", "text_mode", "app_text", "qq_text"), [
    ("together", "bubbles", "嗯，我在。", "（点了点头）嗯，我在。"),
    ("remote", "text", "嗯，我在。", "嗯，我在。"),
])
async def test_hosted_formats_finalized_reply(hosted, link, scene, text_mode, app_text, qq_text):
    hosted.scene.set(scene)
    reply = finalize_reply(CharacterReply(
        text="嗯，我在。", bubbles=["嗯，我在。"], action="（点了点头）",
        emotion="happy", delivery_channel="text",
    ), [], limit=4).reply
    assert reply.action == "点了点头"
    result = await send_reply(hosted, reply, text_mode=text_mode)
    assert result.status == "confirmed"
    body = link.control.feed()[-1]["body"]
    assert (body["text"], body["cue"], body["reaction"]) == (app_text, CUE, REACTION)
    assert hosted.ctx.client.send_private_msg.await_args.args[1] == [
        {"type": "text", "data": {"text": qq_text}},
    ]
    assert hosted.reply_meta.get() is None


async def test_hosted_keeps_generation_scene_across_multiple_bubbles(hosted, link):
    from app.llm.output import parse_reply

    hosted.scene.set("together")

    async def switch_scene(*_args):
        hosted.scene.set("remote")
        return 123

    hosted.ctx.client.send_private_msg.side_effect = switch_scene
    reply = parse_reply('{"action":"（（点了点头））","reply_bubbles":["（点了点头）嗯。","我在。"]}')
    result = await send_reply(hosted, reply, text_mode="bubbles")
    bodies = [event["body"] for event in link.control.feed()]
    assert result.metadata()["scene"] == "together"
    assert [(body["scene"], body["text"]) for body in bodies] == [("together", "嗯。"), ("together", "我在。")]
    assert bodies[0]["cue"]["action"] == "点了点头"
    assert "cue" not in bodies[1]
    qq_texts = [call.args[1][0]["data"]["text"] for call in hosted.ctx.client.send_private_msg.await_args_list]
    assert qq_texts == ["（点了点头）嗯。", "我在。"]


async def test_remote_action_only_fallback_and_multi_segment_reply(hosted, link):
    action = {"type": "text", "data": {"text": "(点了点头)"}}
    speech = {"type": "text", "data": {"text": "我在。"}}
    reply = {"type": "reply", "data": {"id": "123"}}
    assert await hosted.deliver("action-only", 42, [action]) == 123
    body = link.control.feed()[-1]["body"]
    assert body["text"] == ""
    assert body["cue"] == {"action": "点了点头"}
    assert hosted.ctx.client.send_private_msg.await_args.args[1] == [action]

    assert await hosted.deliver("multi-segment", 42, [
        reply, {"type": "text", "data": {"text": "(点了"}}, {"type": "text", "data": {"text": "点头)"}},
        speech,
    ]) == 123
    body = link.control.feed()[-1]["body"]
    assert body["text"] == "我在。"
    assert body["cue"] == {"action": "点了点头"}
    assert hosted.ctx.client.send_private_msg.await_args.args[1] == [reply, speech]


@pytest.mark.parametrize("scene", ["remote", "together"])
async def test_voice_only_delivery_keeps_cue_and_reaction(hosted, link, scene):
    hosted.scene.set(scene)
    tts = SimpleNamespace(enabled=True, synthesize=AsyncMock(return_value=SimpleNamespace(ok=True, audio=b"wav")))
    reply = finalize_reply(CharacterReply(
        text="（点了点头）嗯，我在。", emotion="happy", delivery_channel="voice",
    ), [], limit=4).reply
    result = await send_reply(hosted, reply, tts=tts)
    assert result.actual == "voice" and result.status == "confirmed"
    tts.synthesize.assert_awaited_once_with("嗯，我在。", emotion="happy")
    body = link.control.feed()[-1]["body"]
    assert (body["text"], body["cue"], body["reaction"]) == ("", CUE, REACTION)
    assert link.voice_file(body["voice"]).read_bytes() == b"wav"
    assert hosted.ctx.client.send_private_msg.await_args.args[1][0]["type"] == "record"
    assert hosted.reply_meta.get() is None


async def test_reply_metadata_restores_previous_value_if_send_raises(hosted, monkeypatch):
    previous = {"emotion": "tired"}
    hosted.reply_meta.set(previous)

    async def fail(*args, **kwargs):
        assert hosted.reply_meta.get() == {**CUE, "gesture": "nod", "scene": "remote"}
        raise RuntimeError("send failed")

    monkeypatch.setattr(hosted.ctx.sender, "send_text", fail)
    with pytest.raises(RuntimeError, match="send failed"):
        await send_reply(hosted, CharacterReply(
            text="我在。", action="(点了点头)", emotion="happy", delivery_channel="text",
        ))
    assert hosted.reply_meta.get() is previous


def pair(link, role):
    peer = PinnedClient.pair(link.invite("127.0.0.1", role=role, allow_additional=True), role)
    link.approve()
    return peer


def get(peer, path):
    with closing(PinnedHTTPSConnection(
        peer.host, peer.port, context=peer._context(), pin=peer.pin, timeout=4,
    )) as connection:
        connection.request("GET", path, headers={"Authorization": f"Bearer {peer.token}"})
        with connection.getresponse() as response:
            return response.status, response.headers, response.read()


async def test_life_reports_baseline_emotion(hosted, link, monkeypatch):
    view = SimpleNamespace(plan=None, now=NOW, public=lambda: {"scene": "remote"}, character=SimpleNamespace(
        sub_mood="害羞", remaining_turns=2, intensity=1,
    ))
    hosted.ctx.memory.role_snapshot = lambda _: view
    hosted.ctx.clock = SimpleNamespace(now=lambda: NOW)
    hosted.ctx._stopping = False
    hosted.ctx.models = SimpleNamespace(is_available=lambda _: False)
    monkeypatch.setattr(hosted, "refresh_profile", lambda: None)
    monkeypatch.setattr(hosted, "flush_qq_outbox", AsyncMock(side_effect=lambda: setattr(hosted, "closed", True)))
    await hosted.run()
    phone = pair(link, "client")
    status, _, raw = get(phone, "/life")
    assert status == 200
    assert json.loads(raw)["current"] == {"scene": "remote", "mood_emotion": "shy"}


def test_optional_reply_metadata_passes_event_validation():
    ident = str(uuid4())
    body = {"scene": "remote", "text": "我在。", "at": int(NOW.timestamp())}
    check_event({"state": "queued", "id": ident, "body": {**body, "role": "user"}})
    check_event({"state": "done", "id": "reply-" + ident,
                 "body": {**body, "role": "assistant", "cue": CUE, "reaction": REACTION}}, completed=True)


def test_stage_and_search_are_client_only(link):
    phone = pair(link, "client")
    worker = pair(link, "worker")
    search = "/messages/search?" + urlencode({"q": "  %_\\  ", "limit": 0})
    for path in ("/stage/meta", "/stage", search):
        assert get(worker, path)[0] == 403

    stage = link.data / "companion-stage.html"
    for missing in (True, False):
        if not missing:
            stage.mkdir()
        status, _, raw = get(phone, "/stage/meta")
        assert (status, json.loads(raw)) == (200, {"available": False})
        status, _, raw = get(phone, "/stage")
        assert (status, json.loads(raw)) == (404, {"error": "主世界模型尚未准备"})
    stage.rmdir()
    page = "<!doctype html><title>主世界</title>".encode() * 3000
    stage.write_bytes(page)
    status, _, raw = get(phone, "/stage/meta")
    assert (status, json.loads(raw)) == (200, {
        "available": True, "sha256": hashlib.sha256(page).hexdigest(),
        "size": len(page), "mtime": int(stage.stat().st_mtime),
    })
    status, headers, raw = get(phone, "/stage")
    assert (status, headers["Content-Type"], int(headers["Content-Length"]), raw) == (
        200, "text/html; charset=utf-8", len(page), page,
    )

    for path in ("/messages/search", "/messages/search?q=++", "/messages/search?q=" + "a" * 121):
        status, _, raw = get(phone, path)
        assert (status, json.loads(raw)) == (400, {"error": "请输入搜索关键词"})

    iso = NOW.isoformat()
    epoch = NOW.timestamp() + 0.5
    link.runtime["world"] = "active"
    with closing(Database(link.data / "mutsumi.db")) as database:
        for world, role, content in (
            ("active", "user", "原文 %_\\"),
            ("active", "assistant", "回复 %_\\"),
            ("active", "assistant", "类似 %X\\"),
            ("active", "assistant", "类似 X_\\"),
            ("active", "assistant", "类似 %_X"),
            ("active", "system", "系统 %_\\"),
            ("default", "user", "别处 %_\\"),
        ):
            database.execute("INSERT INTO messages(world_id,conversation_id,role,content,iso,epoch)"
                             " VALUES(?,'private:42',?,?,?,?)", (world, role, content, iso, epoch))
        for _ in range(105):
            database.execute("INSERT INTO messages(world_id,conversation_id,role,content,iso,epoch)"
                             " VALUES('active','private:42','user','边界测试',?,?)", (iso, epoch))
    status, _, raw = get(phone, search)
    assert (status, json.loads(raw)) == (200, {"query": "%_\\", "total": 2, "items": [
        {"id": 2, "role": "assistant", "content": "回复 %_\\", "iso": iso, "at": int(epoch)},
    ]})
    _, _, raw = get(phone, "/messages/search?" + urlencode({"q": "%_\\"}))
    assert [item["id"] for item in json.loads(raw)["items"]] == [2, 1]
    for limit, expected in (("", 50), ("&limit=1000", 100)):
        _, _, raw = get(phone, "/messages/search?" + urlencode({"q": "边界测试"}) + limit)
        found = json.loads(raw)
        assert found["total"] == 105 and len(found["items"]) == expected
    link.runtime.clear()
    _, _, raw = get(phone, search)
    assert [item["id"] for item in json.loads(raw)["items"]] == [7]


def stored_message(ident, iso, *, epoch=None):
    if epoch is None:
        epoch = datetime.fromisoformat(iso).timestamp()
    return StoredMessage(ident, "user", f"对话{ident}", "", iso, epoch)


def test_select_consolidation_segment_waits_for_minimum_or_flushes_closed_segment():
    first = stored_message(1, "2026-12-05T21:00:00+08:00")
    second = stored_message(2, "2026-12-05T21:30:00+08:00")
    next_day = stored_message(3, "2026-12-06T00:01:00+08:00")
    after_gap = stored_message(3, "2026-12-06T04:01:00+08:00", epoch=0)
    assert select_consolidation_segment([first, second, next_day], min_messages=4) == [first, second]
    assert select_consolidation_segment([next_day, after_gap], min_messages=4) == [next_day]
    assert select_consolidation_segment([first, second], min_messages=3) == []
    assert select_consolidation_segment([first, second], min_messages=2) == [first, second]
    assert select_consolidation_segment([first, second], min_messages=3, force=True) == [first, second]
    assert select_consolidation_segment([], min_messages=3, force=True) == []


@pytest.mark.parametrize(("first_iso", "latest_iso"), [
    ("2026-12-05T23:58:00+08:00", "2026-12-06T00:01:00+08:00"),
    ("2026-12-06T09:00:00+08:00", "2026-12-06T13:05:00+08:00"),
])
async def test_consolidator_flushes_closed_segment_before_current_session(store, profile, state, first_iso,
                                                                          latest_iso):
    first = store.add_message("private:42", "user", "上一段")
    latest = store.add_message("private:42", "user", "当前段")
    for ident, iso in ((first, first_iso), (latest, latest_iso)):
        store.db.execute("UPDATE messages SET iso=?, epoch=? WHERE id=?",
                         (iso, datetime.fromisoformat(iso).timestamp(), ident))

    models = SimpleNamespace(is_available=lambda _: True, chat=AsyncMock(return_value=ChatResult(text="{}")))
    consolidator = Consolidator(store=store, profile=profile, state=state, models=models,
                                clock=Clock("Asia/Shanghai", time(0, 30), time(7, 30)), min_messages=3)
    report = await consolidator.consolidate_pending()
    assert report.ok and report.messages_consumed == 1
    prompt = models.chat.await_args.args[1]
    assert "严禁混入前几天或此前记忆包里的旧事件" in prompt[0]["content"]
    assert "上一段" in prompt[1]["content"] and "当前段" not in prompt[1]["content"]
    assert [message.id for message in store.unconsolidated_messages()] == [latest]

    assert await consolidator.consolidate_pending() is None
    assert models.chat.await_count == 1
    report = await consolidator.consolidate_pending(force=True)
    assert report.ok and report.messages_consumed == 1
    assert not store.unconsolidated_messages()
