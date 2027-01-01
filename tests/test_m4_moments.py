"""Moments behavior across the life scheduler, web console, and paired TLS."""

import asyncio
import base64
import http.client
import json
import ssl
from contextlib import closing
from datetime import datetime, time, timedelta
from hashlib import sha256
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

import httpx
import pytest
from fastapi import FastAPI
from PIL import Image

from app.admin.api import get_context, register_admin_routes
from app.admin.clients_api import router as clients_router
from app.companion.moments import MomentsService, recent_moment_notes
from app.companion.webpage_snapshot import render_reading_snapshot
from app.config import CONFIG_FIELDS, Settings
from app.core.clock import Clock
from app.image_gen import PROVIDER_PRESETS, ImageGenService
from app.memory.state import CharacterState
from app.vision.recognize import VisionResult
from clients.sync.host import HostedChannels
from clients.sync.link import Link
from clients.sync.pictures import picture_path, store_picture

NOW = datetime(2026, 12, 7, 16, tzinfo=ZoneInfo("Asia/Shanghai"))
READING = {
    "title": "冬天怎么看盆栽的叶脉",
    "url": "https://www.example.org/articles/leaves",
    "at": NOW.isoformat(),
    "original_text": "叶片上能看到主脉和侧脉。\n\n沿着叶缘也能看出细小的分支。",
    "mutsumi_note": "想等天亮了再去窗边看看。",
}
PHASES = [
    {"start": "08:00", "end": "12:00", "label": "早晨空档", "event": "给盆栽浇水", "is_free": True},
    {"start": "12:00", "end": "17:30", "label": "练琴", "event": "练琴", "is_free": False},
    {"start": "17:30", "end": "23:00", "label": "晚饭后", "event": "在窗边休息", "is_free": True},
    {"start": "23:00", "end": "07:30", "label": "睡觉", "event": "睡觉", "is_free": False},
]


def _png() -> bytes:
    output = BytesIO()
    Image.new("RGB", (20, 14), "#9ab498").save(output, "PNG")
    return output.getvalue()


PNG = _png()
ENCODED = base64.b64encode(PNG).decode("ascii")


@pytest.fixture
def context(tmp_path, db):
    settings = Settings(
        _env_file=None, data_dir=tmp_path, timezone="Asia/Shanghai", admin_token="m4-test", moments_daily_max=2,
        client_channel_enabled=True, moments_comment_delay_min_sec=0, moments_comment_delay_max_sec=0,
        sleep_start=time(23), sleep_end=time(7, 30),
    )
    clock = Clock(settings.timezone, settings.sleep_start, settings.sleep_end, settings=settings)
    clock.now = lambda: NOW
    character = CharacterState(activity="练琴", location="排练室", sub_mood="安静")

    def snapshot(at):
        return SimpleNamespace(
            character=character, plan={"phases": PHASES},
            phase=PHASES[1 if at.hour < 17 else 2], scene={"activity_location": "排练室"},
        )

    async def model(slot, messages, *, json_mode, max_tokens, timeout, retries):
        assert slot == "summarize" and json_mode and max_tokens > 0 and retries == 0
        prompt = messages[0]["content"]
        facts = json.loads(messages[1]["content"])
        if "reply_candidate" in facts:
            assert "独立" in prompt or "校对" in prompt
            result = {"supported": True}
        elif "已经排好" in prompt:
            assert timeout == 12
            result = {"planned_idea": "窗边的一点小事", "reason": "想在有空的时候记下来。"}
        elif "指定的那条评论" in prompt:
            assert facts["target"]["author"] == "user"
            result = {"comment": "那明天再看一次。"}
        elif "刚发的动态" in prompt:
            observation = facts["image_description"]
            result = {"should_like": True, "comment": "那片叶子卷起来了。" if observation else "嗯，记住了。"}
        else:
            assert timeout == 35 and facts["mood"]
            result = {
                "text": "记住了叶子的一点变化。" if facts["reading"] else "弦上的光停了一会儿。",
                "wants_image": True, "image_idea": "玻璃窗旁的吉他琴弦特写，纯景物随手拍",
                "location": "排练室",
            }
        return SimpleNamespace(text=json.dumps(result, ensure_ascii=False))

    vision = AsyncMock(return_value=VisionResult(description="窗边有一片卷起来的叶子"))
    ctx = SimpleNamespace(
        settings=settings, clock=clock, sender=SimpleNamespace(),
        memory=SimpleNamespace(db=db, world_id="private", clock=clock, settings=settings,
                               role_snapshot=snapshot, scheduler=SimpleNamespace()),
        models=SimpleNamespace(chat=AsyncMock(side_effect=model), is_available=lambda slot: slot == "summarize"),
        vision=SimpleNamespace(describe_bytes=vision),
    )
    ctx.moments = MomentsService(ctx)
    return ctx


def _seed_reading(context, **changes):
    record = {**READING, **changes}
    return context.memory.db.execute(
        "INSERT INTO companion_readings(world_id,query,at,content) VALUES(?,?,?,?)",
        (context.memory.world_id, record["title"], NOW.timestamp(), json.dumps(record, ensure_ascii=False)),
    ).lastrowid


async def _drain_moments(service):
    await asyncio.sleep(0)
    await asyncio.gather(*tuple(service._tasks.values()))
    await asyncio.sleep(0)


def test_moments_config_and_snapshot(tmp_path):
    assert CONFIG_FIELDS["moments_daily_max"].maximum == 8
    assert CONFIG_FIELDS["moments_cooldown_hours"].maximum == 48
    assert CONFIG_FIELDS["moments_comment_delay_min_sec"].maximum == 300
    assert CONFIG_FIELDS["moments_comment_delay_max_sec"].maximum == 600
    reading = {**READING, "title": READING["title"] * 18, "original_text": READING["original_text"] * 20}
    key = render_reading_snapshot(tmp_path, reading)
    raw = picture_path(tmp_path, key).read_bytes()
    assert sha256(raw).hexdigest() == key
    with Image.open(BytesIO(raw)) as image:
        assert image.format == "PNG"
        assert image.width == 900 and 900 < image.height <= 1350
        image.load()
        assert len(image.getcolors(maxcolors=65536)) > 30
        footer_gap = image.crop((99, image.height - 133, 801, image.height - 116))
        assert footer_gap.getcolors() == [(footer_gap.width * footer_gap.height, (255, 253, 248))]
    assert render_reading_snapshot(tmp_path, reading) == key


async def test_crud_reactions_thread_notice_and_memory(context, db):
    service = context.moments
    with pytest.raises(ValueError):
        service.create_user_post("   ")
    with pytest.raises(ValueError):
        service.create_user_post(images=["0" * 64])
    with pytest.raises(ValueError):
        service.create_user_post(images_data=[ENCODED] * 10)
    assert service.latest_notice() is None
    post = service.create_user_post(text="   ", images_data=[ENCODED], location="  窗边 ")
    post_id = post["id"]
    assert post["location"] == "窗边" and post["images"] == [sha256(PNG).hexdigest()]
    assert post["comments"] == post["likes"] == []
    await _drain_moments(service)
    reacted = service.get_post(post_id)
    assert reacted["likes"] == ["assistant"]
    comment = reacted["comments"][0]
    assert (comment["author"], comment["text"], comment["reply_to_id"]) == ("assistant", "那片叶子卷起来了。", None)
    context.vision.describe_bytes.assert_awaited_once()
    assert context.vision.describe_bytes.await_args.args[0] == PNG
    notice = service.latest_notice()
    assert notice == {"seq": 1, "kind": "comment", "post_id": post_id, "title": "若叶睦评论了你的动态",
                      "text": comment["text"], "at": NOW.timestamp()}
    assert await service.react_to_user_post(post_id, delay_override=0) is None

    user_comment = service.add_comment(post_id, "user", "  是今天早上拍的。 ", reply_to_id=comment["id"])["comment"]
    assert user_comment["text"] == "是今天早上拍的。" and user_comment["reply_to_author"] == "assistant"
    await _drain_moments(service)
    thread = service.get_post(post_id)["comments"]
    reply = thread[-1]
    assert (reply["reply_to_id"], reply["reply_to_author"], reply["author"]) == (user_comment["id"], "user", "assistant")
    assert service.latest_notice()["seq"] == 2
    assert service.latest_notice()["title"] == "若叶睦回复了你的评论"

    events = db.query("SELECT kind,note,shareable,details_json FROM life_events ORDER BY id")
    assert events[0]["kind"] == "user_moment_posted"
    assert json.loads(events[0]["details_json"]) == {
        "world_id": "private", "post_id": post_id, "image": "窗边有一片卷起来的叶子",
    }
    assert context.vision.describe_bytes.await_count == 1
    assert all(not event["shareable"] for event in events)
    assert events[2]["kind"] == "moment_comment"
    assert any("窗边有一片卷起来的叶子" in note for note in recent_moment_notes(context.memory))

    assert service.toggle_like(post_id)["likes"] == ["assistant", "user"]
    assert service.toggle_like(post_id)["likes"] == ["assistant"]
    assert service.delete_comment(user_comment["id"])
    assert not service.delete_comment(user_comment["id"])
    assert service.get_post(post_id)["comments"][-1]["reply_to_author"] == "user"
    with pytest.raises(FileNotFoundError):
        service.add_comment(post_id, "user", "还在吗", reply_to_id=user_comment["id"])
    assert service.delete_post(post_id)
    assert service.get_post(post_id) is None and not service.list_posts()
    assert db.scalar("SELECT deleted FROM moments_posts WHERE id=?", (post_id,)) == 1
    assert db.scalar("SELECT COUNT(*) FROM moments_comments WHERE deleted=1") == 3
    assert not recent_moment_notes(context.memory)
    assert service.latest_notice()["seq"] == 2
    await service.shutdown()


async def test_shutdown_cancels_scheduled_reactions(context):
    service = context.moments
    context.settings.moments_comment_delay_min_sec = 90
    context.settings.moments_comment_delay_max_sec = 90
    post = service.create_user_post("慢一点再回复。")
    assert service._tasks
    await service.shutdown()
    assert not service._tasks
    assert not service.get_post(post["id"])["comments"]
    context.models.chat.assert_not_awaited()


async def test_post_due_life_and_reading_then_roll_quota_forward(context, db):
    service = context.moments
    key = store_picture(context.settings.data_dir, ENCODED)
    budget = {"canAutoGenerate": True}
    generate = AsyncMock(return_value={"ok": True, "picture_key": key})
    context.image_gen = SimpleNamespace(usage_today=lambda now: budget, generate=generate)
    plan = service.get_plan(NOW)
    due = NOW.replace(hour=17, minute=30)
    assert plan["next_at"] == due.timestamp() and plan["phase_label"] == "晚饭后"
    assert MomentsService(context).get_plan(NOW) == plan
    assert not (await service.maybe_post_moment(due - timedelta(seconds=1)))["ok"]
    assert not (await service.maybe_post_moment(NOW.replace(hour=3), force=True))["ok"]
    context.models.chat.assert_not_awaited()
    life = await service.maybe_post_moment(due)
    assert life["ok"] and life["post"]["images"] == [key] and life["post"]["source_kind"] == "life"
    generate.assert_awaited_once_with(
        "玻璃窗旁的吉他琴弦特写，纯景物随手拍", source="moments",
        mood=context.memory.role_snapshot(due).character.mood_text(), activity="练琴",
        scene_context=f"排练室（拍摄时间 {due.isoformat()}）",
    )
    assert service.latest_notice()["title"] == "若叶睦发了新动态"
    blocked = await service.maybe_post_moment(due + timedelta(minutes=1), force=True)
    assert not blocked["ok"] and "冷却" in blocked["reason"]

    _seed_reading(context, source="shared_document")
    reading_id = _seed_reading(context)
    after_cooldown = due + timedelta(hours=5)
    updated_plan = await service.plan_next_moment(due + timedelta(minutes=2), force_refresh=True)
    assert updated_plan["planned_kind"] == "life"
    assert updated_plan["planned_idea"] == "窗边的一点小事"
    assert updated_plan["next_at"] == after_cooldown.timestamp()
    reflection = await service.maybe_post_moment(after_cooldown, kind="reading")
    post = reflection["post"]
    assert post["source_kind"] == "reading" and post["reading_id"] == reading_id
    assert post["reading_url"] == READING["url"] and post["reading_title"] == READING["title"]
    with Image.open(picture_path(context.settings.data_dir, post["images"][0])) as image:
        assert (image.format, image.width) == ("PNG", 900)
    generate.assert_awaited_once()
    tomorrow = NOW.replace(hour=8) + timedelta(days=1)
    assert reflection["plan"]["next_at"] == tomorrow.timestamp()
    assert service.posted_today(after_cooldown) == 2
    assert service.latest_notice()["seq"] == 2
    assert db.scalar("SELECT COUNT(*) FROM life_events WHERE kind='moment_posted'") == 2
    assert not (await service.maybe_post_moment(after_cooldown, force=True))["ok"]
    assert service.delete_post(post["id"])
    assert service.posted_today(after_cooldown) == 2

    budget["canAutoGenerate"] = False
    assert (await service.maybe_post_moment(tomorrow, force=True, kind="reading"))["ok"] is False
    context.models.chat.side_effect = OSError("model offline")
    tomorrow_post = await service.maybe_post_moment(tomorrow, kind="life")
    # A missing caption cannot turn the current schedule into an automatic public post.
    assert not tomorrow_post["ok"] and "保留原素材" in tomorrow_post["reason"]
    assert service.posted_today(tomorrow) == 0
    generate.assert_awaited_once()
    assert service.latest_notice()["seq"] == 2
    context.settings.moments_daily_max = 0
    assert service.get_plan(tomorrow)["next_at"] is None
    assert not (await service.maybe_post_moment(tomorrow, force=True))["ok"]


@pytest.mark.parametrize("provider", ["minimax", "qwen"])
async def test_life_picture_survives_gallery_deletion_and_reading_can_skip_image(context, db, provider):
    settings = context.settings
    settings.image_gen_enabled = True
    settings.image_gen_api_key = "test"
    settings.image_gen_provider = provider
    settings.image_gen_base_url = PROVIDER_PRESETS[provider]["base_url"]
    settings.image_gen_model = "qwen-image-3.0" if provider == "qwen" else PROVIDER_PRESETS[provider]["model"]

    def generate(request):
        payload = json.loads(request.content)
        assert "subject_reference" not in payload
        if provider == "qwen":
            assert payload["model"] == "qwen-image-3.0-pro"
            return httpx.Response(200, json={"data": [{"b64_json": ENCODED}]})
        return httpx.Response(200, json={"data": {"image_base64": [ENCODED]}})

    image_gen = ImageGenService(db, settings, None, context.clock, world_id=context.memory.world_id,
                                transport=httpx.MockTransport(generate))
    context.image_gen = image_gen
    result = await context.moments.maybe_post_moment(NOW, force=True, kind="life")
    record = image_gen.recent_records()[0]
    assert result["post"]["images"] == [record["picture_key"]]
    assert record["style_mode"] == "scenery_pov"
    assert image_gen.delete_record(record["id"])
    assert picture_path(settings.data_dir, record["picture_key"]).is_file()

    reading_id = _seed_reading(context)
    settings.moments_auto_image = False
    result = await context.moments.maybe_post_moment(NOW + timedelta(hours=5), force=True, kind="reading")
    assert result["ok"] and result["post"]["images"] == []
    assert result["post"]["reading_id"] == reading_id and result["post"]["reading_url"] == READING["url"]


def _tls(link, method, path, body=None, *, token="", status=200):
    ssl_context = ssl.create_default_context(cafile=str(link.directory / "local.crt"))
    ssl_context.check_hostname = False
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    if body is not None:
        headers["Content-Type"] = "application/json"
    with closing(http.client.HTTPSConnection("127.0.0.1", link.port, context=ssl_context, timeout=10)) as conn:
        conn.connect()
        assert sha256(conn.sock.getpeercert(binary_form=True)).hexdigest() == link.pin
        conn.request(method, path, json.dumps(body).encode() if body is not None else None, headers)
        response = conn.getresponse()
        raw = response.read()
        assert response.status == status, (method, path, raw)
    return raw if path.startswith("/pictures/") else json.loads(raw)


def _pair(link, role):
    invitation = parse_qs(urlsplit(link.invite("127.0.0.1", allow_additional=True, role=role)).query)["invite"][0]
    token = _tls(link, "POST", "/pair", {"name": role, "invite": invitation})["token"]
    link.approve()
    return token


async def test_admin_and_pinned_tls_moments_share_feed(context):
    service = context.moments
    service.bind_loop()
    app = FastAPI()
    register_admin_routes(app)
    app.include_router(clients_router)
    app.dependency_overrides[get_context] = lambda: context
    transport = httpx.ASGITransport(app=app)
    with closing(Link(context.settings.data_dir / "pair", context.settings.data_dir, "127.0.0.1", 0,
                      cloud_brain_mode=True)) as link:
        context.channels = HostedChannels(context, link)
        phone = await asyncio.to_thread(_pair, link, "client")
        worker = await asyncio.to_thread(_pair, link, "worker")

        async def phone_call(method, path, body=None, **kwargs):
            return await asyncio.to_thread(_tls, link, method, path, body, token=phone, **kwargs)

        async with httpx.AsyncClient(transport=transport, base_url="http://test", headers={
            "X-Admin-Token": context.settings.admin_token,
        }) as web:
            route = "/api/moments"
            assert (await web.get(f"{route}/status", headers={"X-Admin-Token": ""})).status_code == 401
            status = (await web.get(f"{route}/status")).json()
            assert status["notice"] is None and status["dailyMax"] == 2 and status["postedToday"] == 0
            assert status["plan"]["nextRemainingMinutes"] == 90
            assert "moments_notice" not in await phone_call("GET", "/status")
            assert (await web.post(f"{route}/posts", json={"text": " "})).status_code == 422
            web_post = (await web.post(f"{route}/posts", json={"text": "窗边", "images_data": [ENCODED]})).json()["post"]
            await _drain_moments(service)
            assert await phone_call("GET", f"/pictures/{web_post['images'][0]}") == PNG
            web_picture = await web.get(f"/api/image-gen/picture/{web_post['images'][0]}")
            assert web_picture.status_code == 200 and web_picture.content == PNG
            assert (await phone_call("GET", "/moments"))["items"][0]["id"] == web_post["id"]
            assert (await phone_call("GET", "/status"))["moments_notice"]["kind"] == "comment"

            phone_post = (await phone_call("POST", "/moments", {"text": "从手机发来的动态"}))["post"]
            await _drain_moments(service)
            items = (await web.get(f"{route}/posts", params={"limit": 1})).json()["items"]
            assert [item["id"] for item in items] == [phone_post["id"]]
            assert (await phone_call("GET", f"/moments?before_id={phone_post['id']}&limit=1"))["items"][0]["id"] == web_post["id"]
            path = f"{route}/posts/{phone_post['id']}"
            liked = (await web.post(f"{path}/like")).json()["post"]
            assert "user" in liked["likes"]
            unliked = (await phone_call("POST", f"/moments/{phone_post['id']}/like"))["post"]
            assert "user" not in unliked["likes"]

            comment = (await web.post(f"{path}/comments", json={"text": "这是窗边拍的吗？"})).json()["comment"]
            await _drain_moments(service)
            reply = service.get_post(phone_post["id"])["comments"][-1]
            assert reply["reply_to_id"] == comment["id"]
            tls_comment = (await phone_call(
                "POST", f"/moments/{phone_post['id']}/comments", {"text": "看看叶子", "reply_to_id": reply["id"]},
            ))["comment"]
            await _drain_moments(service)
            assert tls_comment["reply_to_author"] == "assistant"
            assert (await web.get("/api/clients/status")).json()["moments_notice"] == (
                await phone_call("GET", "/status")
            )["moments_notice"]
            assert (await phone_call("DELETE", f"/moments/comments/{tls_comment['id']}"))["ok"]
            assert (await web.delete(f"{route}/comments/{comment['id']}")).json()["ok"]
            assert (await web.delete(f"{route}/posts/{web_post['id']}")).json()["ok"]
            assert (await phone_call("DELETE", f"/moments/{phone_post['id']}"))["ok"]
            assert (await web.get(f"{route}/posts")).json()["items"] == []
            assert (await web.post(f"{path}/like")).status_code == 404

            replan = (await web.post(f"{route}/replan")).json()["plan"]
            assert replan["plannedIdea"] == "窗边的一点小事"
            trigger = (await web.post(f"{route}/trigger", json={"kind": "life", "topic": "琴弦"})).json()
            assert trigger["ok"] and trigger["post"]["author"] == "assistant"
            assert (await web.get(f"{route}/status")).json()["postedToday"] == 1
            assert (await phone_call("GET", "/status"))["moments_notice"]["kind"] == "post"

        for method, path, body in (
            ("GET", "/moments", None), ("POST", "/moments", {"text": "worker", "images_data": [ENCODED]}),
            ("POST", "/moments/1/like", {}), ("POST", "/moments/1/comments", {"text": "worker"}),
            ("DELETE", "/moments/1", None), ("DELETE", "/moments/comments/1", None),
        ):
            await asyncio.to_thread(_tls, link, method, path, body, token=worker, status=403)
        await asyncio.to_thread(_tls, link, "GET", "/moments", status=403)
        worker_status = await asyncio.to_thread(_tls, link, "GET", "/status", token=worker)
        assert "moments_notice" not in worker_status
        await context.channels.stop()
        await service.shutdown()
