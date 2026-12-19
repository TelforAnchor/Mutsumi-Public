import asyncio
import base64
import io
import json
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from html.parser import HTMLParser
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.responses import StreamingResponse
from httpx import ASGITransport, AsyncClient
from PIL import Image

from app.admin.api import get_context
from app.admin.clients_api import router
from app.config import Settings
from app.memory.db import Database
from clients.sync.host import HostedChannels
from clients.sync.link import Link
from clients.sync.verify import Client
from scripts import cloud_gateway

NOW = datetime(2026, 12, 7, 12, tzinfo=UTC)
AT = int(NOW.timestamp())


@contextmanager
def companion(data, cloud=True):
    with closing(Database(data / "mutsumi.db")) as db, closing(Link(
        data / "client-pair", data, "127.0.0.1", 0, cloud_brain_mode=cloud,
    )) as link:
        settings = Settings(
            _env_file=None, data_dir=data, cloud_brain_mode=cloud, client_channel_enabled=True,
            qq_channel_enabled=False, companion_memory_mode="ondemand", admin_token="",
            proactive_enabled=True, proactive_greet_daily=True,
        )
        ctx = SimpleNamespace(
            settings=settings, memory=SimpleNamespace(db=db, world_id="default", scheduler=SimpleNamespace()),
            sender=SimpleNamespace(), clock=SimpleNamespace(now=lambda: NOW),
            access=SimpleNamespace(owner=lambda: SimpleNamespace(peer_id=42)),
        )
        ctx.channels = HostedChannels(ctx, link)
        app = FastAPI()
        app.include_router(router)
        app.dependency_overrides[get_context] = lambda: ctx
        yield ctx, link, app


def pair(link):
    phone = Client(link)
    invite = parse_qs(urlsplit(link.invite("127.0.0.1")).query)["invite"][0]
    phone.token = phone.call("/pair", {"invite": invite, "name": "Android"})["token"]
    link.approve()
    return phone


def web_client(app, base="http://127.0.0.1:8080"):
    return AsyncClient(transport=ASGITransport(app=app, client=("127.0.0.1", 50001)), base_url=base)


def input_message(text, **fields):
    return {"id": str(uuid4()), "scene": "together", "text": text, "at": AT, **fields}


def phone_body(message):
    body = {key: value for key, value in message.items() if key != "id"}
    return {"id": message["id"], "body": {**body, "role": "user"}}


@pytest.mark.parametrize("cloud", [True, False], ids=["cloud-brain", "local-pc-owner"])
async def test_web_and_online_phone_share_inputs_replies_and_uploads(tmp_path, cloud):
    with companion(tmp_path, cloud) as (ctx, link, app):
        phone = await asyncio.to_thread(pair, link)
        assert (await asyncio.to_thread(phone.call, "/status"))["sync_required"] is not cloud

        async def answer(message):
            ident = message.companion_meta["client_id"]
            marker = ctx.channels.reply_meta.set({"emotion": "happy", "gesture": "nod"})
            try:
                payload = [{"type": "text", "data": {"text": "收到 · " + message.text}}]
                await ctx.channels.deliver(ident, 42, payload)
            finally:
                ctx.channels.reply_meta.reset(marker)

        ctx.on_message = answer
        async with web_client(app) as web:
            status = (await web.get("/api/clients/status")).json()
            assert status["online"] and status["owner"] == "pc"
            assert status["mode"] == ("cloud_brain" if cloud else "local")
            assert (await web.post("/api/clients/open", json={"scene": "together"})).json() == {"ok": True}
            assert await asyncio.to_thread(phone.call, "/open", {"scene": "remote"}) == {"ok": True}
            initial = (await web.get("/api/clients/events?tail=300")).json()
            assert initial == {"events": [], "cursor": 0}

            pc_message, mobile_message = input_message("电脑来信"), input_message("手机来信")
            sent, mobile_sent = await asyncio.gather(
                web.post("/api/clients/input", json=pc_message),
                asyncio.to_thread(phone.call, "/input", phone_body(mobile_message)),
            )
            assert sent.status_code == 200 and sent.json() == mobile_sent == {"ok": True}
            pending = (await web.get("/api/clients/events?after=0")).json()["events"]
            assert pending == (await asyncio.to_thread(phone.call, "/events?after=0"))["events"]
            assert {event["id"] for event in pending} == {pc_message["id"], mobile_message["id"]}
            assert all(event["state"] == "queued" for event in pending)

            for _ in pending:
                await ctx.channels.process(*link.control.claim())

            cursor = pending[-1]["seq"]
            replies = (await web.get(f"/api/clients/events?after={cursor}")).json()
            assert replies == await asyncio.to_thread(phone.call, f"/events?after={cursor}")
            assistant = [event["body"] for event in replies["events"] if event["body"]["role"] == "assistant"]
            assert {body["text"] for body in assistant} == {"收到 · 电脑来信", "收到 · 手机来信"}
            assert all(body["reaction"] == {"emotion": "happy", "gesture": "nod"} for body in assistant)
            assert {event["id"] for event in replies["events"] if event["state"] == "done"} >= {
                pc_message["id"], mobile_message["id"],
            }

            picture = io.BytesIO()
            Image.new("RGB", (2, 2), "green").save(picture, format="PNG")
            encoded = base64.b64encode(picture.getvalue()).decode()
            upload, mobile_upload = await asyncio.gather(
                web.post("/api/clients/pictures", json={"data": encoded}),
                asyncio.to_thread(phone.call, "/pictures", {"data": encoded}),
            )
            assert upload.status_code == 200 and upload.json() == mobile_upload
            key = mobile_upload["picture"]
            assert (await web.get("/api/clients/pictures/" + key)).content == picture.getvalue()
            photo = input_message("合照", picture=key, original=key)
            mobile_photo = input_message("手机照片", picture=key)
            pc_result, mobile_result = await asyncio.gather(
                web.post("/api/clients/input", json=photo),
                asyncio.to_thread(phone.call, "/input", phone_body(mobile_photo)),
            )
            assert pc_result.status_code == 200 and mobile_result == {"ok": True}

            if not cloud:
                # Both clients can queue documents during a handshake while the PC still owns the queue.
                link.busy = lambda: False
                link.begin("pc")
                assert link.control.status()["phase"] == "sync"
            document = {"scene": "remote", "at": AT, "data": base64.b64encode(b"Shared notes").decode()}
            pc_doc, phone_doc = await asyncio.gather(
                web.post("/api/clients/documents", json={**document, "id": str(uuid4()), "name": "computer.txt"}),
                asyncio.to_thread(phone.call, "/documents", {**document, "id": str(uuid4()), "name": "phone.txt"}),
            )
            assert pc_doc.status_code == 200 and pc_doc.json() == phone_doc == {"ok": True}
            feed = (await web.get("/api/clients/events?tail=6")).json()["events"]
            assert {body["document_name"] for event in feed if (body := event["body"]).get("document")} == {
                "computer.txt", "phone.txt",
            }
            if not cloud:
                assert link.control.claim() is None
                assert link.cancel_handoff()


async def test_tail_snapshot_is_deduplicated_and_keeps_the_legacy_cursor(tmp_path):
    with companion(tmp_path) as (_, link, app):
        items = [input_message(text) for text in ("较早", "上一条", "最后一条")]
        for item in items:
            link.submit_input(item["id"], phone_body(item)["body"])
            ident, body = link.control.claim()
            link.control.finish(ident, {**body, "role": "assistant", "text": "收到：" + body["text"]})

        async with web_client(app) as web:
            legacy = (await web.get("/api/clients/events?after=0")).json()
            assert len(legacy["events"]) == 12
            tail = (await web.get("/api/clients/events?tail=2")).json()
            assert [event["id"] for event in tail["events"]] == [items[-1]["id"], "reply-" + items[-1]["id"]]
            assert [event["seq"] for event in tail["events"]] == [5, 6]
            assert all(event["state"] == "done" for event in tail["events"])
            assert tail["events"][1]["body"]["text"] == "收到：最后一条"
            assert tail["cursor"] == legacy["events"][-1]["seq"] == 12
            assert (await web.get("/api/clients/events?tail=501")).status_code == 422

            new = input_message("刚刚到达")
            link.submit_input(new["id"], phone_body(new)["body"])
            delta = (await web.get(f"/api/clients/events?tail=2&after={tail['cursor']}")).json()
            assert delta == {"events": [{"seq": 13, "id": new["id"], "state": "queued", "body": phone_body(new)["body"]}]}


async def test_reading_and_search_routes_use_the_phones_world_and_format(tmp_path):
    with companion(tmp_path) as (ctx, link, app):
        db = ctx.memory.db
        article = {"title": "温室", "url": "https://example.com/garden", "original_text": "花园原文",
                   "mutsumi_note": "我记住了那片叶子", "mutsumi_feeling": "有点安心"}
        for world, content in (
            ("default", article), ("default", {"source": "shared_document"}),
            ("other", {"title": "别的档案"}),
        ):
            db.execute("INSERT INTO companion_readings(world_id,query,at,content) VALUES(?,?,?,?)",
                       (world, "植物", AT, json.dumps(content, ensure_ascii=False)))
        for world, role, content in (
            ("default", "assistant", "植物 %_"), ("default", "user", "植物 %_"),
            ("default", "assistant", "植物 AB"), ("other", "assistant", "植物 %_"),
        ):
            db.execute("INSERT INTO messages(world_id,conversation_id,role,content,iso,epoch) "
                       "VALUES(?,'private:42',?,?,?,?)", (world, role, content, NOW.isoformat(), AT))

        phone = await asyncio.to_thread(pair, link)
        async with web_client(app) as web:
            shelf = (await web.get("/api/clients/readings?limit=20&id=0")).json()
            assert shelf == await asyncio.to_thread(phone.call, "/readings?limit=20")
            assert len(shelf["items"]) == 1
            assert {key: shelf["items"][0][key] for key in article} == article
            assert (await web.get("/api/clients/readings?id=1")).json() == shelf
            assert (await web.get("/api/clients/readings?id=2")).json() == {"items": []}
            found = (await web.get("/api/clients/messages/search", params={"q": " %_ ", "limit": 1})).json()
            assert found["query"] == "%_" and found["total"] == 2
            assert [item["role"] for item in found["items"]] == ["user"]
            assert (await web.get("/api/clients/messages/search?q=+")).status_code == 400


async def test_companion_html_contains_the_multidevice_controls(tmp_path):
    with companion(tmp_path) as (_, _, app):
        async with web_client(app) as web:
            response = await web.get("/companion")
    assert response.status_code == 200 and response.headers["content-type"].startswith("text/html")
    ids = []

    class Controls(HTMLParser):
        def handle_starttag(self, tag, attrs):
            if ident := dict(attrs).get("id"):
                ids.append(ident)

    Controls().feed(response.text)
    assert len(ids) == len(set(ids))
    assert {"history", "readings", "searchQuery", "searchAll", "actorStage", "allowAdditional", "pairRole"} <= set(ids)
    assert "action" not in ids
    for text in ("一起阅读", "查看这篇文章", "播放语音", "events?tail=300", "setInterval(refresh, 1000)",
                 "cue-pill", "inlinePicture", "URL.createObjectURL", "voice_text", "云端大脑 · 电脑与手机同时在线",
                 'if (token) headers["X-Admin-Token"] = token'):
        assert text in response.text


async def test_gateway_streams_stage_while_polling_and_preserves_same_origin_writes(tmp_path, monkeypatch):
    with companion(tmp_path) as (ctx, _, upstream):
        ctx.settings.admin_token = "private-test-token"
        stage_started, finish_stage = asyncio.Event(), asyncio.Event()
        upstream_stage = b"<!doctype html>" + b"x" * 2**21

        @upstream.get("/api/clients/stage")
        async def stage():
            async def content():
                yield upstream_stage[:1024]
                stage_started.set()
                await finish_stage.wait()
                yield upstream_stage[1024:]
            return StreamingResponse(content(), media_type="application/octet-stream",
                                     headers={"Content-Length": str(len(upstream_stage)), "Cache-Control": "no-store"})

        # The real stage route uses a disk FileResponse. Hold a stream open at that same proxy path.
        upstream.routes.insert(0, upstream.routes.pop())

        async with web_client(upstream) as poll, web_client(upstream) as bulk:
            settings = SimpleNamespace(onebot_reverse_path="/ws/onebot", data_dir=tmp_path)
            runtime = SimpleNamespace(settings=settings, http=poll, bulk_http=bulk,
                                      outbox=cloud_gateway.CloudOutbox(tmp_path, "fake", "test"),
                                      upstream="http://127.0.0.1:49800", admin_token=ctx.settings.admin_token)
            async with web_client(cloud_gateway.create_gateway_app(runtime)) as web:
                origin = {"Origin": "http://127.0.0.1:8080"}
                stage_task = asyncio.create_task(web.get("/api/clients/stage"))
                try:
                    await asyncio.wait_for(stage_started.wait(), 2)
                    status = await asyncio.wait_for(web.get("/api/clients/status"), 2)
                    assert status.json()["running"]
                    message = input_message("经过 SSH 代理")
                    sent = await web.post("/api/clients/input", headers=origin, json=message)
                    assert sent.status_code == 200 and sent.json() == {"ok": True}
                    tail = await web.get("/api/clients/events?tail=1")
                    assert tail.json()["events"][0]["id"] == message["id"]
                    denied = await web.post("/api/clients/input", headers={"Origin": "https://other.example"},
                                            json=input_message("不同源"))
                    assert denied.status_code == 403
                finally:
                    finish_stage.set()
                    streamed = await stage_task
                assert streamed.headers["content-length"] == str(len(upstream_stage))
                assert streamed.headers["cache-control"] == "no-store"
                assert streamed.content == upstream_stage

                sdk = tmp_path / "sdk.zip"
                sdk.touch()

                def build_stage(data_dir, sdk_zip, *, filename):
                    assert sdk_zip == str(sdk)
                    (data_dir / filename).write_bytes(b"PC stage")
                    return {"bytes": 8, "outfit": "PC outfit"}

                monkeypatch.setattr(cloud_gateway, "prepare_stage", build_stage)
                configured = await web.post("/api/clients/stage", headers=origin, json={"sdk_zip": str(sdk)})
                assert configured.json()["scope"] == "pc"
                stage = await web.get("/api/clients/stage")
                assert stage.content == b"PC stage"
                assert stage.headers["content-security-policy"] == "sandbox"
