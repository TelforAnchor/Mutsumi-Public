import hashlib
import io
import json
import wave
from contextlib import closing
from datetime import datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4
from zoneinfo import ZoneInfo

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.admin.api import get_context
from app.admin.journal_api import router as journal_router
from app.admin.proactive_api import router as proactive_router
from app.companion import learning, reading
from app.companion.delivery import send
from app.companion.reading_records import normalize_reading_record
from app.config import Settings
from app.llm.client import ChatResult
from app.llm.finalize import voice_script
from app.llm.output import parse_reply
from app.memory.db import Database
from app.proactive import contact
from app.qq.sender import Recipient
from app.services import build
from clients.sync.host import HostedChannels
from clients.sync.link import Link, check_event

NOW = datetime(2026, 12, 3, 14, tzinfo=ZoneInfo("Asia/Shanghai"))
URL = "https://example.org/leaves"
TITLE = "叶脉的样子"
EXCERPT = "有些叶脉从叶片中部向两边分开。"
NOTE = "我记住了叶脉从中间分开这一点。"
FEELING = "想回头看看阳台那片叶子。"


def insert_reading(db, content, *, world="default", at=NOW, query="叶脉"):
    return db.execute("INSERT INTO companion_readings(world_id,query,at,content) VALUES(?,?,?,?)",
                      (world, query, at.timestamp(), json.dumps(content, ensure_ascii=False))).lastrowid


@pytest.fixture
async def hosted(tmp_path, monkeypatch):
    settings = Settings(_env_file=None, data_dir=tmp_path, allowed_users=[812345], llm_chat_api_key="fixture",
                        typing_indicator_enabled=False, companion_enabled=True, proactive_enabled=True)
    ctx = build(settings)
    monkeypatch.setattr(ctx.clock, "now", lambda: NOW)
    link = Link(tmp_path / "client-pair", tmp_path, host="127.0.0.1", port=0)
    HostedChannels(ctx, link)
    try:
        yield ctx, link
    finally:
        link.close()
        await ctx.llm_client.close()
        await ctx.memory.stop()


async def test_voice_transcript_reaches_app_without_changing_qq_record(hosted, monkeypatch):
    ctx, link = hosted
    qq, spoken = [], []
    wav = io.BytesIO()
    with wave.open(wav, "wb") as writer:
        writer.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
        writer.writeframes(bytes(1600))

    async def synthesize(text, **kwargs):
        spoken.append(text)
        return SimpleNamespace(ok=True, audio=wav.getvalue())

    async def send_private(user, payload):
        qq.extend(payload)
        return 123

    monkeypatch.setattr(ctx.client, "send_private_msg", send_private)
    reply = parse_reply('{"delivery_channel":"voice","text":"（握紧手机）叶子展开了。"}')
    result = await send(sender=ctx.sender, recipient=Recipient(user_id=812345), reply=reply, stack=ctx.memory,
                        settings=ctx.settings, now=NOW, tts=SimpleNamespace(enabled=True, synthesize=synthesize))
    assert result.status == "confirmed"
    assert spoken == [voice_script(reply, full=True)] == ["叶子展开了。"]
    [event] = link.control.feed()
    assert event["body"]["voice_text"] == spoken[0]
    assert event["body"]["voice"] == hashlib.sha256(wav.getvalue()).hexdigest()
    assert event["body"]["text"] == ""
    assert [part["type"] for part in qq] == ["record"]
    assert set(qq[0]["data"]) == {"file"}


def test_check_event_accepts_typed_assistant_metadata():
    ident = uuid4()
    body = {"role": "assistant", "scene": "remote", "at": int(NOW.timestamp()), "text": "",
            "voice": "a" * 64, "voice_text": "晚安。", "reading_id": 47}
    event = {"state": "done", "id": f"reply-{ident}", "body": body}
    check_event(event, completed=True)
    check_event({**event, "body": {key: body[key] for key in ("role", "scene", "at", "text", "voice")}}, completed=True)
    for key, invalid in (("voice_text", 42), ("reading_id", "47"), ("reading_id", True)):
        with pytest.raises(ValueError):
            check_event({**event, "body": {**body, key: invalid}}, completed=True)
    with pytest.raises(ValueError):
        check_event({"state": "queued", "id": str(ident), "body": {**body, "role": "user", "text": "早。"}})


@pytest.mark.parametrize("content", [
    {"title": TITLE, "url": URL, "original_text": EXCERPT, "mutsumi_note": NOTE, "mutsumi_feeling": FEELING},
    {"pages": [{"title": TITLE, "urls": [URL], "extract": EXCERPT}]},
    {"items": [{"title": TITLE, "url": URL, "text": EXCERPT}]},
    {"title": TITLE, "urls": [URL], "text": EXCERPT},
])
def test_normalize_current_and_legacy_records(content):
    record = normalize_reading_record({"id": 7, "query": "叶脉", "at": NOW.timestamp(), "content": json.dumps(content)})
    assert (record["id"], record["title"], record["url"], record["original_text"]) == (7, TITLE, URL, EXCERPT)
    assert datetime.fromisoformat(record["at"]) == NOW
    assert record["mutsumi_note"] == content.get("mutsumi_note", "")
    assert record["mutsumi_feeling"] == content.get("mutsumi_feeling", "")


@pytest.fixture
def schedule(db, monkeypatch):
    settings = Settings(_env_file=None, companion_enabled=True, companion_memory_mode="hybrid",
                        life_schedule_enabled=True, schedule_reading_enabled=True, llm_chat_api_key="fixture",
                        schedule_reading_cooldown_hours=1, schedule_reading_daily_max=2,
                        schedule_free_moment_enabled=False, resource_game_mode=False)
    clock = SimpleNamespace(now=lambda: NOW, moment=lambda *args: SimpleNamespace(is_sleeping=False))
    role = SimpleNamespace(phase={"phase_id": "free", "event": "在阳台坐一会儿", "is_free": True},
                           plan={"date": NOW.date(), "template_id": "day"}, key="free",
                           character=SimpleNamespace(sub_mood="好奇"))
    calls = []

    async def chat(slot, messages, **kwargs):
        calls.append((slot, messages))
        if "读书笔记" in messages[0]["content"]:
            assert "第一人称「我」" in messages[0]["content"]
            assert json.loads(messages[1]["content"])["original_text"] == EXCERPT
            return ChatResult(text=json.dumps({"mutsumi_note": NOTE, "mutsumi_feeling": FEELING}))
        return ChatResult(text='{"query":"植物叶脉","moment":"在阳台吹风。","share":true}')

    async def post(client, endpoint, **kwargs):
        return httpx.Response(200, request=httpx.Request("POST", endpoint), json={"output": [
            {"type": "web_search_call", "status": "completed", "action": {"sources": [{"url": URL, "title": TITLE}]}},
            {"type": "web_extractor_call", "status": "completed", "urls": [URL], "output": EXCERPT},
        ]})

    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    models = SimpleNamespace(is_available=lambda _: True, chat=chat)
    stack = SimpleNamespace(db=db, world_id="default", clock=clock, role_snapshot=lambda _: role,
                            settings=settings, consolidator=SimpleNamespace(models=models))
    return stack, role, calls


async def test_schedule_frequency_and_force_reading_keep_original_and_note(schedule):
    stack, role, calls = schedule
    db = stack.db
    seed = {"pages": [{"urls": [URL], "extract": EXCERPT}]}
    db.execute("INSERT INTO life_events(kind,at,note,created_at,details_json) VALUES('personal_moment',?,?,?,?)",
               (NOW.isoformat(), "昨天留下的小事", NOW.isoformat(), '{"world_id":"default"}'))
    insert_reading(db, seed, at=NOW - timedelta(minutes=30), query="昨晚的琴弦保养")
    assert "冷却" in (await learning.study(stack, NOW))["reason"]
    assert calls == []
    later = NOW + timedelta(minutes=40)
    stack.clock.now = lambda: later
    automatic = await learning.study(stack, later)
    assert automatic["ok"] and automatic["reading"]["mutsumi_note"] == NOTE
    assert db.scalar("SELECT count(*) FROM life_events WHERE kind='personal_moment'") == 1
    role.key = role.phase["phase_id"] = "next"
    assert "上限" in (await learning.study(stack, later))["reason"]
    stack.settings.schedule_reading_daily_max = 0
    assert "暂停" in (await learning.study(stack, later))["reason"]
    stack.settings.schedule_free_moment_enabled = True
    await learning.study(stack, later)
    assert db.scalar("SELECT count(*) FROM life_events WHERE kind='personal_moment'") == 2
    claim_key = f"study:default:schedule:{NOW.date()}:day:next"
    assert db.get_meta(claim_key) == "done"
    forced = await learning.study(stack, later, force=True, topic="叶子纹路")
    assert forced["ok"] and forced["status"] == "completed"
    assert forced["reading"]["query"] == "叶子纹路"
    saved = json.loads(db.scalar("SELECT content FROM companion_readings ORDER BY id DESC LIMIT 1"))
    assert (saved["title"], saved["url"], saved["original_text"]) == (TITLE, URL, EXCERPT)
    assert (saved["mutsumi_note"], saved["mutsumi_feeling"]) == (NOTE, FEELING)
    assert db.get_meta(claim_key) == "done"
    assert (await learning.study(stack, later, force=True))["reading"]["query"] == "植物叶脉"
    stack.settings.companion_enabled = False
    assert not (await learning.study(stack, later, force=True))["ok"]


async def test_domestic_reading_preserves_fetched_article_if_note_fails(schedule, monkeypatch):
    stack, _, _ = schedule
    original = EXCERPT * 3

    async def page(client, url, *, search=False):
        if search:
            return url, '<h3><a href="https://baike.so.com/example">黄瓜</a></h3>'
        return url, f'<title>{TITLE}</title><meta name="description" content="网页简介"><article>{original}</article>'

    async def unavailable(*args, **kwargs):
        raise ValueError("fixture")

    monkeypatch.setattr(reading, "_page", page)
    monkeypatch.setattr("app.companion.web_research.research", unavailable)
    monkeypatch.setattr(stack.consolidator.models, "chat", unavailable)
    result = await reading.read(stack, "黄瓜", NOW)
    saved = json.loads(stack.db.scalar("SELECT content FROM companion_readings WHERE id=?", (result["reading_id"],)))
    assert (saved["source"], saved["title"], saved["url"]) == ("mainland_interest_reading", TITLE, "https://baike.so.com/example")
    assert saved["original_text"] == original and saved["mutsumi_note"] == ""


@pytest.mark.parametrize("chain", [True, False])
async def test_proactive_reading_intro_and_link_reach_app(hosted, monkeypatch, chain):
    ctx, link = hosted
    ctx.settings.companion_enabled = chain
    ctx.settings.qq_channel_enabled = False
    stack = ctx.memory
    reading_id = insert_reading(stack.db, {"title": TITLE, "url": URL, "original_text": EXCERPT}, world=stack.world_id)
    event = learning._insert(stack.db, "reading-fixture", "reading_found", NOW, "读了叶脉的文章。",
                             {"world_id": stack.world_id, "reading_id": reading_id}, shareable=True)

    async def answer(slot, messages, **kwargs):
        assert "先自然说自己读到了一篇文章" in messages[0]["content"]
        assert f"素材 {event.lastrowid}" in messages[0]["content"]
        return ChatResult(text=json.dumps({
            "text": "刚才翻到一篇写叶脉的，给你看。", "emotion": "calm", "reading_material_id": event.lastrowid,
            "contact": {"send": True, "next_at": (NOW + timedelta(hours=2)).isoformat(),
                        "reason": "晚些再聊", "material_ids": [event.lastrowid]},
        }, ensure_ascii=False))

    monkeypatch.setattr(ctx.models, "chat", answer)
    if not chain:
        from app.proactive.planner import Decision

        monkeypatch.setattr(ctx.proactive, "evaluate", lambda *args, **kwargs: Decision(True, "fixture"))
    outcome = await ctx.proactive.run_once(conversation_id="private:812345", last_user_at=None, stack=stack,
                                            send=True, scheduled=True)
    assert outcome.sent, outcome.blocked_reason
    [stored] = link.control.feed()
    assert stored["body"]["reading_id"] == reading_id
    assert stored["body"]["text"].startswith("刚才翻到一篇")
    assert stack.db.scalar("SELECT shared FROM life_events WHERE id=?", (event.lastrowid,)) == 1


async def test_reading_and_self_planned_admin_routes(hosted, monkeypatch):
    ctx, _ = hosted
    db, world = ctx.memory.db, ctx.memory.world_id
    content = {"items": [{"title": TITLE, "url": URL, "text": EXCERPT}], "mutsumi_note": NOTE}
    ident = insert_reading(db, content, world=world)
    learning._insert(db, "moment-fixture", "personal_moment", NOW, "在阳台吹风。", {"world_id": world}, shareable=True)
    contact.initialize(ctx.memory, "private:812345", NOW, 300)
    followup_id = db.execute("INSERT INTO contact_followups(world_id,conversation_id,operation_id,topic,quote,at,created_at)"
                             " VALUES(?,'private:812345','pending','问问排练','排练',?,?)",
                             (world, NOW.timestamp() + 3600, NOW.isoformat())).lastrowid
    reminder_at = (NOW + timedelta(hours=2)).replace(tzinfo=None).isoformat()
    reminder_id = db.execute("INSERT INTO reminders(world_id,conversation_id,at,text,created_at)"
                             " VALUES(?,'private:812345',?,'浇水',?)", (world, reminder_at, NOW.isoformat())).lastrowid
    calls = []

    async def study(stack, now, *, force, topic):
        calls.append((stack, now, force, topic))
        return learning.study_result("completed", reading={"id": ident})

    monkeypatch.setattr(learning, "study", study)
    app = FastAPI()
    app.include_router(proactive_router)
    app.include_router(journal_router)
    app.dependency_overrides[get_context] = lambda: ctx
    with TestClient(app) as client:
        response = client.get("/api/proactive/reading/status")
        assert response.status_code == 200
        status = response.json()
        assert (status["enabled"], status["cooldownHours"], status["dailyMax"], status["freeMomentEnabled"]) == (True, 0, 4, True)
        assert (status["readToday"], status["lastReadAt"], status["cooldownRemainingMinutes"]) == (1, NOW.isoformat(), 0)
        assert status["webResearchModel"] == ctx.settings.web_research_model
        assert status["recentMoments"][0]["note"] == "在阳台吹风。"
        [record] = status["recentReadings"]
        assert (record["id"], record["originalText"], record["mutsumiNote"]) == (ident, EXCERPT, NOTE)
        for request in ({"json": {"topic": "植物"}}, {}):
            response = client.post("/api/proactive/reading/trigger", **request)
            assert response.status_code == 200 and response.json()["reading"] == {"id": ident}
        assert calls == [(ctx.memory, NOW, True, "植物"), (ctx.memory, NOW, True, "")]
        status = client.get("/api/proactive/status").json()
        assert {"next_at", "reason", "last_sent", "unanswered"} <= status["chain"].keys()
        assert [item["id"] for item in status["followups"]] == [followup_id]
        assert status["reminders"] == [{"id": reminder_id, "text": "浇水", "at": reminder_at, "status": "pending", "wake": False}]
        [record] = client.get("/api/journal/records?kind=readings").json()["items"]
        assert record["record"] == content and record["at"] == NOW.timestamp()
        assert (record["title"], record["url"], record["originalText"], record["mutsumiNote"], record["mutsumiFeeling"]) == (
            TITLE, URL, EXCERPT, NOTE, "",
        )


def test_link_readings_scope_roles_and_id(tmp_path):
    with closing(Database(tmp_path / "mutsumi.db")) as db:
        first = insert_reading(db, {"items": [{"title": TITLE, "url": URL, "text": EXCERPT}]}, world="active")
        article = insert_reading(db, {"pages": [{"urls": [URL], "extract": EXCERPT}], "mutsumi_note": NOTE}, world="active")
        doc = insert_reading(db, {"source": "shared_document", "text": "文件原文"}, world="active")
        other = insert_reading(db, {"original_text": "其他分区"})
    (tmp_path / "owner-binding.json").write_text('{"peer_id":812345,"world_id":"active"}', encoding="utf-8")
    with closing(Link(tmp_path / "client-pair", tmp_path, host="127.0.0.1", port=0)) as link:
        with link.control.transaction() as db:
            for role in ("client", "worker"):
                db.execute("INSERT INTO peers(token,name,role,device_id) VALUES(?,?,?,?)",
                           (hashlib.sha256(role.encode()).hexdigest(), role, role, str(uuid4())))
        with httpx.Client(base_url=f"https://127.0.0.1:{link.port}", verify=False, trust_env=False) as http:
            headers = {"Authorization": "Bearer client"}
            response = http.get("/readings", headers=headers)
            assert response.status_code == 200
            assert [item["id"] for item in response.json()["items"]] == [article, first]
            link.runtime["world"] = "default"
            assert [item["id"] for item in http.get("/readings", headers=headers).json()["items"]] == [other]
            link.runtime["world"] = "active"
            assert http.get("/readings?limit=0", headers=headers).json()["items"] == response.json()["items"][:1]
            [row] = http.get(f"/readings?id={article}", headers=headers).json()["items"]
            assert (row["url"], row["original_text"], row["mutsumi_note"]) == (URL, EXCERPT, NOTE)
            assert http.get(f"/readings?id={other}", headers=headers).json() == {"items": []}
            [document] = http.get(f"/readings?id={doc}&include_docs=1", headers=headers).json()["items"]
            assert document["kind"] == "document"
            assert http.get("/readings", headers={"Authorization": "Bearer worker"}).status_code == 403
            assert http.get("/readings").status_code == 403
            assert http.post("/readings", headers=headers).status_code == 405
