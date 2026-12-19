import asyncio
import base64
import hashlib
import json
import threading
import wave
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock
from zipfile import ZipFile

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image
from starlette.websockets import WebSocketDisconnect
from websockets.asyncio.server import serve

from app.admin.api import get_context
from app.admin.clients_api import router as clients_router
from app.config import Settings
from app.core.ratelimit import DailyBudget
from app.qq.sender import Recipient, Sender
from clients.sync.host import HostedChannels
from clients.sync.link import Link
from scripts.cloud_gateway import GatewayRuntime, create_gateway_app
from scripts.local_edge_worker import PinnedClient, PinnedHTTPSConnection, sync_cloud_mirror


@pytest.fixture
def cloud_link(tmp_path):
    link = Link(tmp_path / "client-pair", tmp_path, "127.0.0.1", 0, cloud_brain_mode=True)
    try:
        yield link
    finally:
        link.close()


def pair(link, role):
    peer = PinnedClient.pair(link.invite("127.0.0.1", role=role), role)
    link.approve()
    return peer


def tls_request(peer, method, path, *, body=None, headers=None):
    headers = dict(headers or {})
    if peer.token:
        headers["Authorization"] = f"Bearer {peer.token}"
    with closing(PinnedHTTPSConnection(
        peer.host, peer.port, context=peer._context(), pin=peer.pin, timeout=4,
    )) as connection:
        connection.request(method, path, body, headers)
        with connection.getresponse() as response:
            return response.status, response.headers, response.read()


@pytest.fixture
def console_upstream():
    calls = []
    page = b"<!doctype html><title>Cloud console</title>"
    png = b"\x89PNG\r\n\x1a\n\x00\xff"

    class AdminHandler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def handle_request(self):
            content = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            calls.append((self.command, self.path, self.headers, content))
            if self.path == "/":
                status, content_type, raw = 200, "text/html; charset=utf-8", page
            elif self.path == "/assets/icon.png":
                status, content_type, raw = 200, "image/png", png
            elif self.path.startswith("/api/config"):
                status = {"POST": 201, "PUT": 202, "PATCH": 200, "DELETE": 204}.get(self.command, 200)
                content_type, raw = "application/json", content or b'{"ok":true}'
                if status == 204:
                    raw = b""
            else:
                status, content_type, raw = 404, "text/plain; charset=utf-8", b"missing"
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(raw)

        do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = do_HEAD = handle_request

    with ThreadingHTTPServer(("127.0.0.1", 0), AdminHandler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield server.server_port, calls, page, png
        finally:
            server.shutdown()
            thread.join()


def test_console_requires_client_and_proxies_http_without_link_lock(cloud_link, console_upstream):
    port, calls, page, png = console_upstream
    worker = pair(cloud_link, "worker")
    phone = pair(cloud_link, "client")
    anonymous = PinnedClient(phone.url, phone.pin)
    assert tls_request(phone, "GET", "/console/")[0] == 503
    cloud_link.admin_upstream = f"http://127.0.0.1:{port}"
    cloud_link.admin_token = "upstream-token"

    for peer in (anonymous, worker):
        assert tls_request(peer, "GET", "/console/")[0] == 403
        assert tls_request(peer, "PUT", "/console/api/config", body=b"{}")[0] == 403
    assert not calls

    with cloud_link.lock:
        for root in ("/console", "/console/"):
            status, headers, content = tls_request(phone, "GET", root)
            assert (status, headers["Content-Type"], content) == (200, "text/html; charset=utf-8", page)
        status, headers, content = tls_request(phone, "HEAD", "/console/")
        assert (status, int(headers["Content-Length"]), content) == (200, len(page), b"")
        status, headers, content = tls_request(phone, "GET", "/console/assets/icon.png")
        assert (status, headers["Content-Type"], content) == (200, "image/png", png)
        assert tls_request(phone, "GET", "/console/missing")[::2] == (404, b"missing")

        path = "/api/config?key=a%2Fb&flag="
        assert tls_request(phone, "GET", "/console" + path)[::2] == (200, b'{"ok":true}')
        payload = '{"value":"若叶睦"}'.encode()
        for method, status in [("POST", 201), ("PUT", 202), ("PATCH", 200)]:
            assert tls_request(phone, method, "/console" + path, body=payload, headers={
                "Content-Type": "application/json; charset=utf-8",
                "X-Admin-Token": "spoofed",
                "Origin": phone.url,
            })[::2] == (status, payload)
            verb, target, sent_headers, raw = calls[-1]
            assert (verb, target, raw) == (method, path, payload)
            assert sent_headers["Content-Type"] == "application/json; charset=utf-8"
            assert sent_headers["X-Admin-Token"] == "upstream-token"
            assert sent_headers["Host"] == f"127.0.0.1:{port}"
            assert sent_headers["Origin"] == cloud_link.admin_upstream
            assert sent_headers.get("Authorization") is None
        assert tls_request(phone, "DELETE", "/console/api/config")[::2] == (204, b"")

    forwarded = len(calls)
    for path in ("/api/system/shutdown", "/api/system/console", "/api/system/%73hutdown/"):
        status, _, content = tls_request(phone, "POST", "/console" + path)
        assert status == 403
        assert json.loads(content) == {"error": "手机端不允许关闭云端大脑"}
    assert len(calls) == forwarded


def apk_fixture(version):
    buffer = BytesIO()
    with ZipFile(buffer, "w") as archive:
        archive.writestr("AndroidManifest.xml", f"version={version}")
    return buffer.getvalue()


def test_admin_publishes_latest_apk_and_only_paired_apps_download_it(cloud_link):
    phone = pair(cloud_link, "client")
    worker = pair(cloud_link, "worker")
    anonymous = PinnedClient(phone.url, phone.pin)
    app = FastAPI()
    app.include_router(clients_router)
    app.dependency_overrides[get_context] = lambda: SimpleNamespace(
        settings=SimpleNamespace(admin_token="release-admin"), channels=SimpleNamespace(link=cloud_link),
    )
    endpoint = "/api/clients/app-release"
    credentials = {"X-Admin-Token": "release-admin"}
    apk10, apk11 = apk_fixture(10), apk_fixture(11)
    fields = {"version_code": 10, "version_name": "1.0", "notes": "first"}
    with TestClient(app) as admin:
        assert admin.get(endpoint).status_code == 401
        assert admin.post(endpoint, json=fields).status_code == 401
        assert admin.get(endpoint, headers=credentials).json() == {"available": False}
        assert json.loads(tls_request(phone, "GET", "/app/version")[2]) == {"available": False}
        assert tls_request(phone, "GET", "/app/apk")[0] == 404

        result = admin.post(endpoint, headers=credentials, json={
            **fields, "data_b64": base64.b64encode(apk10).decode("ascii"),
        })
        assert result.status_code == 200 and result.json()["version_code"] == 10
        assert tls_request(phone, "GET", "/app/apk")[2] == apk10
        for name in ("mutsumi-10.apk", "stale.part", "old-release.txt"):
            (cloud_link.apk_dir / name).write_bytes(b"old")

        result = admin.post(endpoint, headers=credentials,
                            data={"version_code": "11", "version_name": "1.1", "notes": "latest"},
                            files={"file": ("v11.apk", apk11, "application/vnd.android.package-archive")})
        assert result.status_code == 200, result.text
        release = result.json()
        assert release == admin.get(endpoint, headers=credentials).json()
        assert release == {
            "available": True, "version_code": 11, "version_name": "1.1",
            "sha256": hashlib.sha256(apk11).hexdigest(), "size": len(apk11),
            "notes": "latest", "published_at": release["published_at"],
        }
        assert type(release["published_at"]) is int and release["published_at"] > 0
        assert {path.name for path in cloud_link.apk_dir.iterdir()} == {"mutsumi-latest.apk", "release.json"}
        assert admin.post(endpoint, headers=credentials, json={**fields, "data_b64": "AAAA"}).status_code == 400

    with cloud_link.lock:
        assert json.loads(tls_request(phone, "GET", "/app/version")[2]) == release
        status, headers, content = tls_request(phone, "GET", "/app/apk")
    assert (status, content) == (200, apk11)
    assert headers["Content-Type"] == "application/vnd.android.package-archive"
    assert headers["X-Apk-Sha256"] == hashlib.sha256(content).hexdigest()
    assert int(headers["Content-Length"]) == len(content)
    assert tls_request(phone, "POST", "/app/apk")[0] == 405
    for peer in (worker, anonymous):
        for path in ("/app/version", "/app/apk"):
            assert tls_request(peer, "GET", path)[0] == 403

    (cloud_link.apk_dir / "mutsumi-latest.apk").write_bytes(apk11[:-1])
    assert json.loads(tls_request(phone, "GET", "/app/version")[2]) == {"available": False}
    assert tls_request(phone, "GET", "/app/apk")[0] == 404


async def test_cloud_voice_and_picture_reach_app_and_qq(cloud_link, tmp_path, db):
    settings = Settings(_env_file=None, data_dir=tmp_path, client_channel_enabled=True,
                        qq_channel_enabled=True, cloud_brain_mode=True)
    qq = SimpleNamespace(send_private_msg=AsyncMock(return_value=123))
    sender = Sender(qq, settings, DailyBudget(tmp_path / "budget.json", 100), db)
    context = SimpleNamespace(settings=settings, sender=sender, client=qq,
                              memory=SimpleNamespace(db=db, world_id="default", scheduler=SimpleNamespace()))
    channels = HostedChannels(context, cloud_link)
    phone = pair(cloud_link, "client")
    buffer = BytesIO()
    with wave.open(buffer, "wb") as output:
        output.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
        output.writeframes(b"\x80\x01" * 800)
    wav = buffer.getvalue()

    assert await sender.send_voice(Recipient(user_id=42), wav)
    assert not list((tmp_path / "tts").glob("voice-*.wav"))
    user, segments = qq.send_private_msg.await_args.args
    assert user == 42
    assert segments == [{"type": "record", "data": {"file": "base64://" + base64.b64encode(wav).decode()}}]
    event = json.loads(tls_request(phone, "GET", "/events")[2])["events"][-1]["body"]
    assert tls_request(phone, "GET", f"/voice/{event['voice']}")[::2] == (200, wav)

    settings.stickers_dir.mkdir()
    sticker = settings.stickers_dir / "表情 包.png"
    Image.new("RGB", (2, 2)).save(sticker)
    picture = [{"type": "image", "data": {"file": sticker.as_uri()}}]
    assert await channels.deliver("sticker", 42, picture) == 123
    assert picture[0]["data"]["file"] == sticker.as_uri()
    encoded = qq.send_private_msg.await_args.args[1][0]["data"]["file"]
    assert encoded == "base64://" + base64.b64encode(sticker.read_bytes()).decode()
    event = json.loads(tls_request(phone, "GET", "/events")[2])["events"][-1]["body"]
    assert tls_request(phone, "GET", f"/pictures/{event['picture']}")[::2] == (200, sticker.read_bytes())

    outside = tmp_path / "outside.wav"
    outside.write_bytes(wav)
    assert await channels.deliver("outside", 42, [
        {"type": "text", "data": {"text": "仍可在 App 查看"}},
        {"type": "record", "data": {"file": str(outside)}},
    ]) < 0
    assert qq.send_private_msg.await_count == 2
    assert channels.receipt("outside") == {"app": "stored", "qq": "failed"}

    assert not await sender.send_voice(Recipient(user_id=42), wav, preflight=lambda: False)
    assert not list((tmp_path / "tts").glob("voice-*.wav"))


def test_cloud_health_when_napcat_is_disconnected(tmp_path, monkeypatch):
    monkeypatch.setenv("MUTSUMI_DATA_DIR", str(tmp_path))
    from app import main

    settings = Settings(_env_file=None, data_dir=tmp_path, cloud_brain_mode=True, qq_channel_enabled=True)
    monkeypatch.setattr(main, "get_settings", lambda: settings)
    app = main.create_app()
    worker = SimpleNamespace(done=lambda: False)
    app.state.context = SimpleNamespace(settings=settings, client=SimpleNamespace(connected=False),
                                        channels=SimpleNamespace(worker=worker))
    client = TestClient(app)
    result = client.get("/health")
    assert result.status_code == 200
    assert result.json()["status"] == "ok"
    assert result.json()["onebotConnected"] is False
    assert result.json()["companionWorkerRunning"] is True
    app.state.context.client.connected = True
    worker.done = lambda: True
    result = client.get("/health")
    assert result.status_code == 503
    assert result.json()["companionWorkerRunning"] is False
    app.state.context.client.connected = False
    app.state.context.channels = None
    assert client.get("/health").status_code == 503


async def test_cloud_desktop_uses_native_chat_signal_and_live_mood(monkeypatch):
    commands = []
    pet = SimpleNamespace(
        process=SimpleNamespace(pid=11, poll=lambda: None), config={"auto_react": True},
        command=lambda action, **values: commands.append((action, values["packet"])) or True,
    )
    runtime = GatewayRuntime.__new__(GatewayRuntime)
    runtime.pet, runtime._stopping = pet, False
    runtime.upstream, runtime.admin_token = "http://127.0.0.1", "fixture"
    responses = iter([
        {"cursor": 10, "events": []},
        {"events": [{"seq": 11, "body": {"role": "assistant", "cue": {"action": "点了点头"},
                                            "reaction": {"emotion": "happy"}}}]},
    ])
    requests = []

    async def fetch(url, **kwargs):
        payload = next(responses)
        requests.append((url, kwargs))
        if len(requests) in {2, 4}:
            runtime._stopping = True
        return SimpleNamespace(raise_for_status=lambda: None, json=lambda: payload)

    runtime.http = SimpleNamespace(get=fetch)
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    await runtime._watch_cloud_replies()
    assert [item[1]["params"] for item in requests] == [{"tail": 1, "desktop_after": 0}, {"after": 10, "desktop_after": 0}]
    runtime._stopping = False
    responses = iter([{"current": {"mood_emotion": "shy"}}] * 2)
    await runtime._watch_cloud_mood()
    assert commands == [
        ("react", {"kind": "chat", "emotion": "happy", "gesture": "nod", "world": "cloud"}),
        ("react", {"kind": "mood", "emotion": "shy", "world": "cloud"}),
    ]


def test_mirror_prunes_only_expired_shared_originals(cloud_link, tmp_path):
    worker = pair(cloud_link, "worker")
    mirror = tmp_path / "mirror"
    retained = {
        "media/shared-originals/current": b"current voice",
        "media/companion-pictures/picture": b"cloud picture",
    }
    for relative, content in retained.items():
        source = cloud_link.data / relative
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_bytes(content)
    local = {
        "media/companion-pictures/local-picture": b"local picture",
        "mutsumi.db": b"latest consistent database",
        "archives/history": b"archive",
        "stickers/local": b"local sticker",
        "client-pair/keep": b"pair state",
    }
    expired = "media/shared-originals/stale/subfile"
    for relative, content in {**local, expired: b"old voice"}.items():
        destination = mirror / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(content)

    assert sync_cloud_mirror(worker, mirror)["pruned"] == 1
    assert not (mirror / expired).exists()
    for relative, content in {**retained, **local}.items():
        assert (mirror / relative).read_bytes() == content
    assert sync_cloud_mirror(worker, mirror)["pruned"] == 0


@pytest.mark.parametrize("path", ["/ws/onebot", "/ws/napcat"])
async def test_gateway_relays_napcat_websocket_both_ways(path):
    async def cloud(connection):
        assert connection.request.path == path + "?access_token=a%2Bb&flag="
        assert connection.request.headers["Authorization"] == "Bearer napcat-token"
        assert connection.request.headers["Origin"] == "http://napcat.test"
        assert await connection.recv() == "napcat-event"
        await connection.send(b"\x00cloud-action")
        assert await connection.recv() == b"\x01napcat-result"
        await connection.send("cloud-confirmation")
        await connection.close(4001, "cloud closed")

    async with serve(cloud, "127.0.0.1", 0) as upstream:
        runtime = SimpleNamespace(
            settings=SimpleNamespace(onebot_reverse_path="/ws/napcat"),
            tunnel_port=upstream.sockets[0].getsockname()[1],
        )
        app = create_gateway_app(runtime)

        def napcat():
            client = TestClient(app, client=("127.0.0.1", 50000))
            with client.websocket_connect(path + "?access_token=a%2Bb&flag=", headers={
                "Authorization": "Bearer napcat-token", "Origin": "http://napcat.test",
            }) as ws:
                ws.send_text("napcat-event")
                assert ws.receive_bytes() == b"\x00cloud-action"
                ws.send_bytes(b"\x01napcat-result")
                assert ws.receive_text() == "cloud-confirmation"
                with pytest.raises(WebSocketDisconnect) as closed:
                    ws.receive_text()
                assert (closed.value.code, closed.value.reason) == (4001, "cloud closed")

        await asyncio.wait_for(asyncio.to_thread(napcat), timeout=10)

    foreign = TestClient(app, client=("192.0.2.10", 50000))
    with pytest.raises(WebSocketDisconnect) as rejected, foreign.websocket_connect(path):
        pytest.fail("non-loopback WebSocket accepted")
    assert rejected.value.code == 1008


def test_stalled_raw_tcp_client_does_not_block_link_tls_accept(tmp_path):
    import http.client
    import socket
    import ssl

    from clients.sync.link import Link

    link = Link(tmp_path / "pair", tmp_path / "data", host="127.0.0.1", port=0, cloud_brain_mode=True)
    stalled = socket.create_connection(("127.0.0.1", link.port), timeout=5)
    try:
        # Hold the raw TCP socket open without sending a TLS ClientHello.
        # A subsequent paired client request must still complete immediately.
        ctx = ssl.create_default_context(cafile=str(link.directory / "local.crt"))
        ctx.check_hostname = False
        with closing(http.client.HTTPSConnection("127.0.0.1", link.port, context=ctx, timeout=5)) as conn:
            conn.request("GET", "/status")
            resp = conn.getresponse()
            assert resp.status == 403
            resp.read()
    finally:
        stalled.close()
        link.close()


def test_gateway_proxy_overrides_empty_lowercase_admin_token():
    import httpx

    seen = {}

    async def fake_request(method, url, *, headers=None, content=b""):
        seen["headers"] = dict(headers or {})
        return httpx.Response(200, json={"ok": True})

    runtime = SimpleNamespace(
        settings=SimpleNamespace(onebot_reverse_path="/ws/onebot"),
        tunnel_port=49800,
        upstream="http://127.0.0.1:49800",
        admin_token="real-secret-token",
        http=SimpleNamespace(request=fake_request),
    )
    app = create_gateway_app(runtime)
    client = TestClient(app, client=("127.0.0.1", 50001))
    res = client.get("/api/clients/status", headers={"X-Admin-Token": "", "x-admin-token": ""})
    assert res.status_code == 200
    token_keys = [k for k in seen["headers"] if k.lower() == "x-admin-token"]
    assert token_keys == ["X-Admin-Token"]
    assert seen["headers"]["X-Admin-Token"] == "real-secret-token"
