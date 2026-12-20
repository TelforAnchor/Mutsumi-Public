"""No real contacts or image services. Exercise the same API, sender, database and change feed."""

# ruff: noqa: F811
import asyncio
import json
import threading
from types import SimpleNamespace

import pytest
from test_gui_backend import PNG_BYTES, _upload, client  # noqa: F401

from app.admin.image_gen_api import router
from app.companion.delivery import send
from app.companion.expression import checked_reply
from app.config import Settings
from app.llm.finalize import finalize_reply
from app.llm.output import CharacterReply, parse_reply
from app.llm.protocol import parse_game_comment
from app.qq.sender import Recipient
from app.services import build
from clients.sync.control import Control
from clients.sync.host import HostedChannels
from clients.sync.replica import import_phone_history


@pytest.fixture
def context(tmp_path):
    ctx = build(Settings(_env_file=None, data_dir=tmp_path, allowed_users=[123456], qq_channel_enabled=False))
    try:
        yield ctx
    finally:
        ctx.memory.db.close()


@pytest.fixture
def hosted(context, tmp_path):
    assert context.sender.permitted(Recipient.from_conversation_id("private:123456"))
    context.settings.sticker_enabled = True
    context.settings.sticker_probability = 0
    context.settings.qq_channel_enabled = False
    context.settings.client_channel_enabled = True
    link = SimpleNamespace(runtime={}, lock=threading.RLock(), control=Control(tmp_path / "test-control.db"))
    return HostedChannels(context, link)


def test_editor_preview_and_rename(client, context, hosted):
    _upload(client, "开心.png")
    base = "/api/stickers"
    first = client.get(base).json()["flat"][0]
    fields = dict(
        key=first["key"],
        enabled=True,
        description="轻轻挥手",
        aliases=["挥手"],
        intents=["问好"],
        scene="remote",
        exact_only=False,
    )
    assert client.put(base + "/entry", json=fields).status_code == 200
    assert client.post(base + "/rename", json={"name": "开心.png", "tag": "问候"}).status_code == 200
    for mode, tag in (("exact", "开心"), ("exact", "挥手"), ("intent", "问好")):
        req = dict(mode=mode, tag=tag)
        hit = client.post(base + "/test", json=req).json()
        assert hit["name"] == "问候.png" and client.get(hit["url"]).content == PNG_BYTES
        assert not client.post(base + "/test", json={**req, "scene": "together"}).json()["ok"]
    assert not context.visuals.history
    assert client.put(base + "/options", json=dict(allow_solo=False)).status_code == 200
    assert not context.visuals.select(tag="问候", solo=True).item
    assert client.put(base + "/options", json=dict(avoid_recent=21)).status_code == 422
    assert client.put(base + "/entry", json={**fields, "reset": True}).status_code == 200
    assert not context.visuals.select(tag="挥手").item


def test_confirmed_only_and_lru(context, hosted):
    lib = context.visuals
    root = context.settings.stickers_dir
    root.mkdir(exist_ok=True, parents=True)
    for i in range(4):
        (root / f"开心{i}.png").write_bytes(PNG_BYTES + bytes([i]))
    (root / "开心副本.png").write_bytes(PNG_BYTES + b"\0")
    choice = lib.select(intent="开心")
    assert choice.size == 4
    lib.record(choice, "remote", "unknown")
    assert lib.select(intent="开心").item == choice.item
    seen = []
    for _ in range(8):
        c = lib.select(intent="开心")
        assert c.item["key"] not in seen[-3:]
        seen.append(c.item["key"])
        lib.record(c, "remote", "confirmed")
        assert lib.select(tag=c.item["tag"]).item["key"] == seen[-1]
    assert seen[:4] == seen[4:]
    assert not lib.select(tag="已移除", intent="开心").item
    lib.options.update(allow_proactive=False, allow_together=False)
    assert not lib.select(intent="开心", proactive=True).item
    assert not lib.select(intent="开心", scene="together").item
    context.settings.sticker_enabled = False
    assert not lib.select(intent="开心").item


async def deliver(ctx, reply, scene, **options):
    return await send(
        sender=ctx.sender,
        recipient=Recipient.from_conversation_id("private:123456"),
        reply=reply,
        stack=ctx.memory,
        settings=ctx.settings,
        now=ctx.clock.now(),
        scene=scene,
        **options,
    )


@pytest.mark.asyncio
async def test_real_hosted_sticker(context, hosted, client):
    _upload(client, "抱抱.png")
    raw = '{"send_sticker":"抱抱","text":"","reply_bubbles":[],"inner_thought":"想靠近一点。"}'
    parsed = await checked_reply(None, [], raw)
    assert not finalize_reply(parsed, [], limit=3).fallback
    assert parse_game_comment(raw).wants_sticker
    assert parse_game_comment('{"should_speak":false,"send_sticker":"抱抱"}') is None
    for scene, kind in [("remote", "sticker"), ("together", "gesture"), ("together", "sticker")]:
        reply = parse_reply(raw)
        reply.sticker_as_message = scene == "together" and kind == "sticker"
        if kind == "gesture":
            reply.action = "向他伸手"
        sent = await deliver(context, reply, scene)
        assert sent.status == "confirmed" and sent.visual["kind"] == kind
        assert ("同处动作神态示意" if kind == "gesture" else "发送表情包") in sent.delivered[0]
        event = hosted.link.control.tail(1)["events"][0]
        assert event["id"] == sent.event_id and event["body"]["text"] == ""
        assert event["body"]["picture"] == sent.visual["key"]
    assert len(hosted.link.control.feed()) == 3
    missing = await deliver(context, CharacterReply(send_sticker="无"), "remote")
    assert not missing.delivered and missing.status == "cancelled"
    assert context.visuals.counts["confirmed"] == 3
    text = await deliver(
        context, CharacterReply(text="谢谢。", emotion="happy", delivery_channel="text"), "remote"
    )
    assert text.delivered == ["谢谢。"] and not text.visual
    assert not hosted.link.control.tail(1)["events"][0]["body"].get("picture")


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["ok", "cancel", "lost", "budget", "timeout"])
async def test_late_scene(context, hosted, client, monkeypatch, case):
    client.app.include_router(router)
    context.settings.image_gen_enabled = True
    assert client.put("/api/stickers/options", json={"scene_enabled": True}).is_success
    control = hosted.link.control
    jobs = context.visuals.scenes
    gate = asyncio.Event()
    calls = []

    async def render(idea, **kwargs):
        assert kwargs["source"] == "scene" and kwargs["preflight"]()
        calls.append(idea)
        await gate.wait()
        if case == "timeout":
            raise TimeoutError()
        if case == "budget":
            return {"ok": False, "error": "预算不足"}
        import base64

        from clients.sync.pictures import store_picture

        return dict(
            ok=True,
            picture_key=store_picture(context.settings.data_dir, base64.b64encode(PNG_BYTES).decode()),
            id=7,
            estimated_cost_cny=0.02,
        )

    monkeypatch.setattr(context.image_gen, "generate", render)
    reply = CharacterReply(text="给你。", action="递出笔", scene_image="窗前", delivery_channel="text")
    sent = await deliver(context, reply, "together")
    assert sent.status == "confirmed" and sent.event_id
    first = control.tail(10)
    assert len(first["events"]) == 1 and "picture" not in first["events"][0]["body"]
    await asyncio.sleep(0)
    assert len(calls) == 1, jobs.recent()
    jobs.submit(sent.event_id, reply, context.memory, context.clock.now())
    if case == "cancel":
        assert client.post(f"/api/image-gen/scenes/{sent.event_id}/cancel").is_success
    if case == "lost":
        with control.transaction() as db:
            db.execute("DELETE FROM events WHERE id=?", (sent.event_id,))
    gate.set()
    await asyncio.gather(*jobs.tasks)
    jobs.recover()
    await asyncio.gather(*jobs.tasks)
    assert len(calls) == 1 and hosted.work_count == 0
    task = client.get("/api/image-gen/scenes").json()["items"][0]
    assert (
        task["state"]
        == dict(ok="done", cancel="cancelled", lost="failed", budget="failed", timeout="unknown")[case]
    ), task
    changes = control.feed(first["cursor"])
    if case == "ok":
        assert len(changes) == 1 and changes[0]["id"] == sent.event_id
        assert changes[0]["body"]["media_version"] == 1 and len(control.tail(10)["events"]) == 1
        assert task["cost"] == 0.02 and task["record_id"] == 7
    else:
        assert not changes


def test_mobile_return_is_idempotent(context, hosted):
    data = context.settings.data_dir
    (data / "owner-binding.json").write_text(
        json.dumps(dict(world_id=context.memory.world_id, peer_id=123456))
    )
    key = "a" * 64
    body = dict(
        role="assistant",
        scene="remote",
        text="",
        picture=key,
        at=1700000000,
        visual=dict(key=key, kind="sticker", tag="挥手", description="轻轻挥手"),
    )
    event = dict(id="reply-unit", state="done", body=body, character_impression="有点舍不得。")
    for _ in range(2):
        import_phone_history(data, [event])
    rows = context.memory.db.query("SELECT content,meta_json FROM messages WHERE role='assistant'")
    assert len(rows) == 1 and rows[0]["content"] == "〔发送表情包：轻轻挥手〕"
    assert json.loads(rows[0]["meta_json"])["visual"]["key"] == key
    assert context.visuals.mobile()["recent"] == [key]
