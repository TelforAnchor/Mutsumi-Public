import base64
import json
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

from app.admin.api import get_context
from app.admin.clients_api import router as clients_router
from app.admin.proactive_api import router as proactive_router
from app.companion import learning
from app.config import Settings, TypingPacing
from app.core.clock import Clock
from app.llm.pipeline import DialogPipeline
from app.memory.inbox import Inbox
from app.qq.sender import Recipient, Sender
from app.vision.recognize import VisionResult, VisionService
from clients.sync.control import Control
from clients.sync.host import HostedChannels
from clients.sync.link import Link
from clients.sync.pictures import store_picture
from clients.sync.verify import Client

NOW = datetime(2026, 12, 7, 16, 0, tzinfo=ZoneInfo("Asia/Shanghai"))
AT = int(NOW.timestamp())


def event(text="", **extra):
    return {"id": str(uuid4()), "scene": "remote", "text": text, "at": AT, **extra}


def event_body(payload):
    return {**{key: value for key, value in payload.items() if key != "id"}, "role": "user"}


def enqueue(control, text="", **extra):
    payload = event(text, **extra)
    control.enqueue(payload["id"], event_body(payload))
    return payload["id"]


@pytest.mark.parametrize("fails", [False, True])
async def test_claim_batch_routes_scene_order_and_finishes_all_items(tmp_path, monkeypatch, fails):
    control = Control(tmp_path / "control.db")
    times = iter([100, 103, 104, 105])
    monkeypatch.setattr("clients.sync.control.time", SimpleNamespace(time=lambda: next(times)))
    reading_quote = {"kind": "reading", "id": "1"}
    message_quote = {"kind": "message", "id": "new", "snippet": "之前那句"}
    first = enqueue(control, picture="composite", original="original", quote=reading_quote)
    second = enqueue(control, "  看这里  ", at=AT + 3, picture="plain", quote=message_quote,
                     document="file", document_name="聊聊.txt")
    third = enqueue(control, "主世界", scene="together")
    fourth = enqueue(control, "回到聊天")
    assert control.claim_batch(8, now=110.9) is None
    items = control.claim_batch(8, now=111)
    assert [ident for ident, _ in items] == [first, second]
    assert [row["state"] for row in control.tail(4)["events"]] == ["running", "running", "queued", "queued"]

    host = object.__new__(HostedChannels)
    host.ctx = SimpleNamespace(access=SimpleNamespace(owner=lambda: SimpleNamespace(peer_id=42)))
    host.link = SimpleNamespace(control=control)

    async def handle(msg, scene):
        assert (msg.text, msg.timestamp, scene) == ("看这里", AT + 3, "remote")
        assert msg.companion_meta["client_id"] == second
        assert msg.companion_meta["batch_ids"] == [first, second]
        assert msg.companion_meta["quote"] == message_quote
        assert msg.companion_meta["document_name"] == "聊聊.txt"
        assert [ref.companion_picture for ref in msg.images] == ["composite", "original", "plain"]
        assert [seg.data["file"] for seg in msg.segments if seg.type == "image"] == ["composite", "original", "plain"]
        if fails:
            raise RuntimeError("interrupted")

    host.handle = handle
    if fails:
        with pytest.raises(RuntimeError, match="interrupted"):
            await host.process_batch(items)
    else:
        await host.process_batch(items)
    assert [row["state"] for row in control.tail(4)["events"]][:2] == [
        "interrupted" if fails else "done",
    ] * 2
    assert [ident for ident, _ in control.claim_batch(8, now=113)] == [third]
    assert control.claim()[0] == fourth


def test_claim_batch_migrates_old_rows_and_caps_the_wait(tmp_path, monkeypatch):
    path = tmp_path / "legacy.db"
    ident = str(uuid4())
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE events(seq INTEGER PRIMARY KEY,id TEXT UNIQUE,body TEXT NOT NULL,state TEXT NOT NULL)")
        db.execute("INSERT INTO events(id,body,state) VALUES(?,?,'queued')",
                   (ident, json.dumps(event_body(event("原来的消息", at=100)))))
    control = Control(path)
    monkeypatch.setattr("clients.sync.control.time", SimpleNamespace(time=lambda: 122))
    newest = enqueue(control, "继续")
    assert control.claim_batch(8, now=122.9) is None
    assert [item[0] for item in control.claim_batch(8, now=123)] == [ident, newest]


@pytest.fixture
def hosted(db, tmp_path):
    with closing(Link(tmp_path / "pair", tmp_path, "127.0.0.1", 0, cloud_brain_mode=True)) as link:
        settings = Settings(_env_file=None, client_channel_enabled=True, qq_channel_enabled=False,
                            data_dir=tmp_path, companion_memory_mode="hybrid")
        sender = Sender(SimpleNamespace(), settings, SimpleNamespace(try_consume=lambda _: True))
        ctx = SimpleNamespace(
            settings=settings, sender=sender, clock=SimpleNamespace(now=lambda: NOW),
            memory=SimpleNamespace(db=db, world_id="default", scheduler=SimpleNamespace()),
            access=SimpleNamespace(owner=lambda: SimpleNamespace(peer_id=42)),
        )
        ctx.channels = HostedChannels(ctx, link)
        yield ctx, link


async def test_web_and_phone_accept_bare_pictures_and_persist_the_same_quote_schema(hosted, store):
    ctx, link = hosted
    phone = Client(link)
    invite = parse_qs(urlsplit(link.invite("127.0.0.1")).query)["invite"][0]
    phone.token = phone.call("/pair", {"invite": invite, "name": "Android"})["token"]
    link.approve()
    app = FastAPI()
    app.include_router(clients_router)
    app.dependency_overrides[get_context] = lambda: ctx
    image = BytesIO()
    Image.new("RGB", (2, 2), "green").save(image, "PNG")
    picture = store_picture(link.data, base64.b64encode(image.getvalue()).decode())

    cursor = ctx.memory.db.execute(
        "INSERT INTO companion_readings(world_id,query,at,content) VALUES('default',?,?,?)",
        ("植物", AT, json.dumps({"title": "叶脉", "url": "https://example.org/leaves",
                               "original_text": "原文记录", "mutsumi_note": "小睦的笔记"})),
    )
    reading_quote = {"kind": "reading", "id": cursor.lastrowid, "author": "  若叶睦 · 一起阅读  ",
                     "title": "  备用标题  ", "snippet": "备用摘录", "ignored": True}
    message_quote = {"kind": "message", "id": "a" * 100, "author": "我", "snippet": "上一句话", "unused": 1}
    failed = event()
    web_sent = event(picture=picture, quote=reading_quote)
    phone_sent = event(picture=picture, quote=message_quote)
    with TestClient(app) as web:
        assert web.post("/api/clients/input", json=failed).status_code == 422
        assert phone.call("/input", {"id": failed["id"], "body": event_body(failed)}, status=409)
        assert web.post("/api/clients/input", json=web_sent).json() == {"ok": True}
        phone_payload = {"id": phone_sent["id"], "body": event_body(phone_sent)}
        assert phone.call("/input", phone_payload) == {"ok": True}
        assert phone.call("/input", phone_payload) == {"ok": True}
        no_quote = event("普通消息", quote={"kind": "unknown", "snippet": "不保留"}, scene="together")
        assert web.post("/api/clients/input", json=no_quote).status_code == 200
        web_events = web.get("/api/clients/events").json()
        assert web_events == phone.call("/events")

    web_event, phone_event, plain_event = web_events["events"]
    assert web_event["body"]["quote"] == {
        "kind": "reading", "id": str(cursor.lastrowid), "author": "若叶睦 · 一起阅读",
        "title": "备用标题", "snippet": "备用摘录",
    }
    assert phone_event["body"]["quote"] == {
        "kind": "message", "id": "a" * 80, "author": "我", "snippet": "上一句话",
    }
    assert "quote" not in plain_event["body"]

    pipeline = object.__new__(DialogPipeline)
    pipeline.settings = ctx.settings
    pipeline.asr = None
    pipeline.vision = object.__new__(VisionService)
    pipeline.vision.settings = ctx.settings
    pipeline.stats = {"images": 0}
    inbox = Inbox(ctx.memory.db)

    async def describe(message):
        for ref in message.images:
            assert await pipeline.vision.fetch_original(ref) == image.getvalue()
        return [VisionResult(description="绿色小图")]

    pipeline.vision.describe_message = describe
    expected = ["叶脉", "https://example.org/leaves", "小睦的笔记", "原文记录"]

    async def handle(message, scene):
        assert message.text == ""
        assert not any(segment.type == "text" for segment in message.segments)
        context = await pipeline._quoted_block(ctx.memory, message)
        assert all(item in context for item in expected)
        content = await pipeline._compose_user_content(message)
        assert "绿色小图" in content
        assert inbox.receive(message, store.world_id)
        inbox.record_user(message, store, content)
        assert store.recent_messages(message.conversation_id)[0].content == content
        assert message.text == ""

    ctx.channels.handle = handle
    await ctx.channels.process(*link.control.claim())
    expected[:] = ["他引用了这条历史消息", "我：上一句话"]
    await ctx.channels.process(*link.control.claim())
    rows = link.control.tail(3)["events"][:2]
    assert [(row["state"], row["body"]["text"]) for row in rows] == [("done", ""), ("done", "")]


async def test_reply_bubbles_use_configured_gap_before_storing(hosted, monkeypatch):
    ctx, link = hosted
    assert Settings(_env_file=None).debounce_seconds == 8.0
    pace = TypingPacing()
    assert (pace.bubble_gap_min_ms, pace.bubble_gap_max_ms) == (850, 1250)

    def gap(low, high):
        assert (low, high) == (850, 1250)
        return 1000

    async def sleep(seconds):
        assert seconds == 1.0
        assert [row["body"]["text"] for row in link.control.feed()] == ["第一条"]

    monkeypatch.setattr("app.qq.sender.jitter_ms", gap)
    monkeypatch.setattr("app.qq.sender.asyncio", SimpleNamespace(sleep=sleep))
    ctx.channels.scene.set("remote")
    assert await ctx.sender.send_bubbles(Recipient(user_id=42), ["第一条", "第二条"], typing=False)
    assert [row["body"]["text"] for row in link.control.feed()] == ["第一条", "第二条"]


def test_web_composer_keeps_attachments_and_quotes_separate_from_visible_text():
    html = Path("app/admin/companion.html").read_text(encoding="utf-8")
    for fake in ("给你发张图", "给你看这张合照", "一起看看这张图", "刚看了你那篇"):
        assert fake not in html
    for marker in ('id="picturePreview"', 'id="quotePreview"', 'id="photoFile"', 'button("引用"',
                   "stagePicture({", "body.quote", "openReading(quote.id)", "setInterval(refresh, 1000)"):
        assert marker in html
    assert html.count('api("input", "POST"') == 1
    assert "添加到消息" in Path("app/admin/picture-editor.html").read_text(encoding="utf-8")
    assert 'b.optJSONObject("quote")' in Path("clients/android/CompanionActivity.java").read_text(encoding="utf-8")


@pytest.fixture
def reading_stack(db):
    settings = Settings(_env_file=None, companion_enabled=True, companion_memory_mode="hybrid",
                        life_schedule_enabled=True, schedule_reading_enabled=True, resource_game_mode=False,
                        schedule_reading_daily_max=2, schedule_reading_cooldown_hours=2)
    clock = Clock(settings.timezone, settings.sleep_start, settings.sleep_end)
    clock.now = lambda: NOW

    def role(at):
        phases = [
            {"phase_id": "sleep", "label": "睡觉", "event": "睡觉", "start": "00:00", "end": "07:30"},
            {"phase_id": "morning", "label": "早饭后", "event": "浇水", "start": "08:00", "end": "09:00"},
            {"phase_id": "class", "event": "上课", "start": "09:00", "end": "17:30"},
            {"phase_id": "evening", "label": "晚饭后", "event": "吉他", "start": "17:30", "end": "22:00"},
        ]
        phase = phases[3 if at.hour >= 17 else 2]
        return SimpleNamespace(plan={"date": at.date(), "template_id": "day", "phases": phases},
                               phase=phase, key=phase["phase_id"], character=SimpleNamespace(sub_mood="好奇"))

    models = SimpleNamespace(is_available=lambda _: False)
    return SimpleNamespace(db=db, world_id="default", settings=settings, clock=clock, role_snapshot=role,
                           consolidator=SimpleNamespace(models=models))


def add_reading(stack, at, query="叶脉"):
    row = stack.db.execute("INSERT INTO companion_readings(world_id,query,at,content) VALUES(?,?,?,?)",
                           (stack.world_id, query, at.timestamp(), '{"title":"叶脉","original_text":"摘录"}'))
    return row.lastrowid


def test_reading_plan_reuse_and_refresh_respect_cooldown_and_quota(reading_stack):
    stack = reading_stack
    plan = learning.ensure_reading_plan(stack, NOW)
    assert plan["next_at"] == NOW.replace(hour=17, minute=30).timestamp()
    assert plan["phase_label"] == "晚饭后"
    assert plan["planned_topic"] and plan["reason"]
    assert learning.ensure_reading_plan(stack, NOW + timedelta(minutes=10)) == plan

    add_reading(stack, NOW - timedelta(minutes=10))
    assert learning.get_reading_plan(stack, NOW)["next_at"] == (NOW + timedelta(minutes=110)).timestamp()
    add_reading(stack, NOW)
    tomorrow = (NOW + timedelta(days=1)).replace(hour=8)
    assert learning.get_reading_plan(stack, NOW)["next_at"] == tomorrow.timestamp()
    stack.settings.schedule_reading_daily_max = 0
    assert learning.ensure_reading_plan(stack, NOW)["status"] == "paused"


async def test_study_waits_until_plan_then_reads_and_replans(reading_stack, monkeypatch):
    stack = reading_stack
    stack.settings.schedule_reading_daily_max = 1
    models = stack.consolidator.models
    models.is_available = lambda _: True
    searches = []

    async def decide(models, instruction, facts):
        assert facts["planned_topic"] == plan["planned_topic"]
        return {}

    async def research(stack, query, url, at, **kwargs):
        searches.append(query)
        return {"reading_id": add_reading(stack, at, query), "original_text": "摘录"}

    monkeypatch.setattr(learning, "_decide", decide)
    monkeypatch.setattr(learning, "research", research)
    plan = await learning.plan_next_reading(stack, NOW)
    assert "距离下次计划阅读时间还有 90 分钟" in (await learning.study(stack, NOW))["reason"]
    assert searches == []
    due = datetime.fromtimestamp(plan["next_at"], stack.clock.tz)
    stack.clock.now = lambda: due
    assert (await learning.study(stack, due))["ok"]
    assert searches == [plan["planned_topic"]]
    assert learning.get_reading_plan(stack, due)["next_at"] == (NOW + timedelta(days=1)).replace(hour=8).timestamp()


async def test_free_moment_can_precede_reading_in_the_same_phase(reading_stack, monkeypatch):
    stack = reading_stack
    evening = NOW.replace(hour=18)
    stack.clock.now = lambda: evening
    add_reading(stack, evening - timedelta(minutes=90))
    stack.consolidator.models.is_available = lambda _: True
    questions = []

    async def decide(models, instruction, facts):
        questions.append(facts["planned_topic"])
        return {"moment": "把琴谱理了一下。"}

    async def research(stack, query, url, at, **kwargs):
        return {"reading_id": add_reading(stack, at, query), "original_text": "摘录"}

    monkeypatch.setattr(learning, "_decide", decide)
    monkeypatch.setattr(learning, "research", research)
    assert "还有 30 分钟" in (await learning.study(stack, evening))["reason"]
    assert stack.db.scalar("SELECT count(*) FROM life_events WHERE kind='personal_moment'") == 1
    assert questions == [""]
    due = evening + timedelta(minutes=30)
    stack.clock.now = lambda: due
    assert (await learning.study(stack, due))["ok"]
    assert questions[-1]
    assert stack.db.scalar("SELECT count(*) FROM life_events WHERE kind='personal_moment'") == 1


def test_reading_status_is_synchronous_and_replan_can_use_the_model(reading_stack):
    stack = reading_stack
    models = stack.consolidator.models
    calls = []
    models.is_available = lambda slot: slot == "summarize"

    async def chat(slot, messages, **kwargs):
        calls.append((slot, kwargs["timeout"]))
        return SimpleNamespace(text=json.dumps({"planned_topic": "吉他弦距", "reason": "晚饭后想弄清弦距怎么量。"}))

    models.chat = chat
    ctx = SimpleNamespace(memory=stack, clock=stack.clock, settings=stack.settings)
    app = FastAPI()
    app.include_router(proactive_router)
    app.dependency_overrides[get_context] = lambda: ctx
    with TestClient(app) as web:
        status = web.get("/api/proactive/reading/status").json()
        assert status["nextAt"] == NOW.replace(hour=17, minute=30).isoformat()
        assert status["planUpdatedAt"] == NOW.isoformat()
        assert status["nextRemainingMinutes"] == 90 and status["phaseLabel"] == "晚饭后"
        assert status["plannedTopic"] and status["planReason"] and not calls
        response = web.post("/api/proactive/reading/replan")
        assert response.status_code == 200 and calls == [("summarize", 12.0)]
        assert response.json()["plannedTopic"] == "吉他弦距"
        assert response.json()["planReason"] == "晚饭后想弄清弦距怎么量。"
        assert web.get("/api/proactive/reading/status").json() == response.json()
        stack.settings.schedule_reading_enabled = False
        assert web.get("/api/proactive/reading/status").json()["nextAt"] == ""
