import asyncio
import json
import sqlite3
import threading
from contextlib import asynccontextmanager, closing
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from httpx import ASGITransport, AsyncClient

from app.admin.api import require_admin
from app.admin.clients_api import router, takeover_link
from app.config import Settings, get_settings
from app.memory.db import Database
from clients.sync import control as control_module
from clients.sync import link as link_module
from clients.sync.control import Conflict, Control
from clients.sync.host import HostedChannels
from clients.sync.link import Link
from clients.sync.replica import digest, stable
from clients.sync.verify import Client, verify


@pytest.fixture
def clock(monkeypatch):
    clock = SimpleNamespace(now=100.0, wall=1_800_000_000)
    monkeypatch.setattr(link_module, "time", SimpleNamespace(monotonic=lambda: clock.now, time=lambda: clock.wall))
    monkeypatch.setattr(control_module, "time", SimpleNamespace(time=lambda: clock.wall))
    return clock


@pytest.fixture
def memory(tmp_path):
    db = Database(tmp_path / "mutsumi.db")
    (tmp_path / "owner-binding.json").write_text(json.dumps({"peer_id": 12345, "world_id": "default"}), "utf8")
    try:
        yield db
    finally:
        db.close()


@pytest.fixture
def make_link(tmp_path, memory):
    links = []

    def create(**options):
        link = Link(tmp_path / "client-pair", tmp_path, "127.0.0.1", 0, **options)
        links.append(link)
        return link

    yield create
    for link in reversed(links):
        if link.worker.is_alive():
            link.close()


def pair(link, name="Phone", uri=None):
    client = Client(link)
    invite = parse_qs(urlsplit(uri or link.invite("127.0.0.1")).query)["invite"][0]
    client.token = client.call("/pair", {"invite": invite, "name": name})["token"]
    link.approve()
    return client


def event(state="queued"):
    return {
        "id": str(uuid4()), "state": state,
        "body": {"role": "user", "text": "离线记录", "scene": "remote", "at": 1_800_000_000},
    }


def channels_for(link, memory):
    settings = Settings(_env_file=None, data_dir=link.data)
    now = datetime.fromisoformat("2026-12-09T10:00:00+08:00")
    context = SimpleNamespace(
        settings=settings,
        memory=SimpleNamespace(db=memory, settings=settings, world_id="default", scheduler=SimpleNamespace(), role_snapshot=lambda _: SimpleNamespace(
            public=lambda: {}, plan=None, now=now,
        )),
        sender=SimpleNamespace(), models=SimpleNamespace(is_available=lambda _: True),
        clock=SimpleNamespace(now=lambda: now), weather=None, moments=None, _stopping=False,
    )
    channels = HostedChannels(context, link)
    context.channels = channels
    channels.refresh_profile = lambda: None
    channels.flush_qq_outbox = AsyncMock()
    channels.greet_open_chat = AsyncMock()
    link.busy = lambda: False
    return channels


async def test_invalid_view_cache_does_not_stop_claiming_inputs(make_link, memory):
    link = make_link(cloud_brain_mode=True)
    channels = channels_for(link, memory)
    memory.set_meta("life:seasonal_seed:tokyo", "fixture with invalid JSON")
    channels.view = {"current": {"scene": "remote"}}
    phone = pair(link)
    rejected = event()
    rejected["body"]["text"] = "字" * 100_001
    assert phone.call("/input", rejected, status=409)["code"] == "invalid_input"
    accepted = event()
    phone.call("/input", accepted)
    with link.control.transaction() as db:
        db.execute("UPDATE events SET received_at=1")
    channels.process_batch = AsyncMock(side_effect=lambda _: setattr(channels, "closed", True))
    await asyncio.wait_for(channels.run(), timeout=4)
    channels.process_batch.assert_awaited_once_with([(accepted["id"], accepted["body"])])
    assert channels.view == {"current": {"scene": "remote"}}


def admin_client(channels):
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[require_admin] = lambda: channels.ctx
    app.dependency_overrides[takeover_link] = lambda: channels.link
    return TestClient(app)


@pytest.mark.parametrize("target", ["phone", "pc"])
@pytest.mark.parametrize("draining", [True, False])
async def test_status_cannot_extend_handshake_and_queued_work_resumes(target, draining, make_link, clock, memory):
    link = make_link()
    channels = channels_for(link, memory)
    phone = pair(link)
    if draining:
        link.busy = lambda: True
        with pytest.raises(Conflict, match="在途任务"):
            link.begin(target)
    else:
        link.begin(target)
    expected_stage = "draining" if draining else "awaiting_handshake"
    assert link.handoff_info()["stage"] == expected_stage
    assert link.handoff_info()["timeout_seconds"] == 60
    queued = event()
    phone.call("/input", queued)
    for elapsed in (15, 30, 59):
        clock.now = 100.0 + elapsed
        assert phone.call("/status")["target"] == target
        assert link.last_contact == clock.now
        assert link.handoff_info()["remaining_seconds"] == 60 - elapsed
        assert not channels.acquire()
        assert link.control.claim() is None
    assert (link.sync_started, link.transfer_progress) == (100.0, 0.0)

    processed = asyncio.Event()

    async def process_batch(items):
        assert items == [(queued["id"], queued["body"])]
        processed.set()

    channels.process_batch = process_batch
    channels.worker = asyncio.create_task(channels.run())
    try:
        clock.now = 160.0
        clock.wall += 60
        if draining:
            # Cover the HTTP recovery path and the worker's recovery without another request.
            assert phone.call("/status")["phase"] == "ready"
        await asyncio.wait_for(processed.wait(), timeout=2)
        state = link.control.status()
        assert (state["owner"], state["phase"], state["target"], state["proof"], state["snapshot"]) == (
            "pc", "ready", "", "", "",
        )
        assert channels.acquire()
        channels.release()
        assert not link.recover_disconnected_follower()
    finally:
        await channels.stop()


def test_live_chunks_use_idle_timeout_instead_of_handshake_timeout(make_link, clock):
    link = make_link(handshake_timeout=60, transfer_idle_timeout=25)
    phone = pair(link)
    job = link.begin("phone")
    chunk = job["snapshot"]["files"]["mutsumi.db"]["parts"][0]
    for now in (155.0, 172.0, 190.0):
        clock.now = now
        assert digest(phone.call(f"/chunks/{chunk}")) == chunk
        assert link.transfer_progress == now
        assert link.handoff_info() == {
            "stage": "transferring", "remaining_seconds": 25, "timeout_seconds": 25,
            "target": "phone", "owner": "pc", "phase": "sync",
        }
        assert not link.recover_disconnected_follower(now + 24.9)
    clock.now = 214.0
    assert phone.call("/status")["phase"] == "sync"
    phone.call("/events")
    assert link.transfer_progress == 190.0
    assert link.recover_disconnected_follower(215.0)
    assert phone.call("/status")["phase"] == "ready"
    phone.call(f"/chunks/{chunk}", status=404)
    phone.call("/commit", {"proof": job["proof"], "id": job["snapshot"]["id"]}, status=409)


def test_restarted_pc_handoff_gets_fresh_timeout(make_link, clock):
    link = make_link(handshake_timeout=12)
    link.begin("pc")
    link.close()
    clock.now = 240.0
    restarted = make_link(handshake_timeout=12)
    assert restarted.sync_started == 240.0
    assert restarted.handoff_info()["remaining_seconds"] == 12
    assert not restarted.recover_disconnected_follower(251.9)
    assert restarted.recover_disconnected_follower(252.0)


def test_admin_cancel_handoff_and_force_takeover(make_link, memory):
    link = make_link()
    phone = pair(link)
    channels = channels_for(link, memory)
    link.begin("phone")
    with admin_client(channels) as admin:
        status = admin.get("/api/clients/status").json()
        assert status["handoff_stage"] == "awaiting_handshake"
        assert status["handoff_timeout_seconds"] == 60
        response = admin.post("/api/clients/cancel-handoff")
        assert response.status_code == 200
        assert response.json()["cancelled"] is True
        assert response.json()["phase"] == "ready"
        assert response.json()["handoff_stage"] == "idle"
        assert admin.post("/api/clients/cancel-handoff").json()["cancelled"] is False
        grant = phone.commit(link.begin("phone"))
        assert admin.post("/api/clients/cancel-handoff").status_code == 409
        state = admin.post("/api/clients/force-pc-takeover").json()
        assert (state["owner"], state["phase"], state["epoch"]) == ("pc", "ready", grant["epoch"] + 1)


@pytest.mark.parametrize("takeover", ["timeout", "cloud", "admin"])
async def test_startup_takes_over_and_reconciles_phone_history(make_link, memory, tmp_path, monkeypatch, clock, takeover):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "app-import"))
    get_settings.cache_clear()
    from app import main

    get_settings.cache_clear()
    link = make_link()
    phone = pair(link)
    grant = phone.commit(link.begin("phone"))
    offline = event("done")
    phone.call("/sync", {"epoch": grant["epoch"] - 1, "events": [offline]}, status=409)
    link.close()
    settings = Settings(
        _env_file=None, data_dir=tmp_path, cloud_brain_mode=takeover == "cloud", admin_token="test-admin",
    ).model_copy(
        update={"client_link_port": 0, "handoff_timeout_seconds": 0.05 if takeover == "timeout" else 60},
    )
    monkeypatch.setattr(main, "get_settings", lambda: settings)
    monkeypatch.setattr(main, "load_runtime_settings", lambda value: value)
    ready = asyncio.Event()

    @asynccontextmanager
    async def running(app, settings, link):
        app.state.link = link
        app.state.startup_state = "ready"
        ready.set()
        yield

    monkeypatch.setattr(main, "running_context", running)
    app = FastAPI()
    app.include_router(router)
    async with main.lifespan(app):
        if takeover == "cloud":
            assert ready.is_set()
        else:
            assert app.state.startup_state == "waiting_for_phone"
            assert not ready.is_set()
        if takeover == "admin":
            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as http:
                path = "/api/clients/force-pc-takeover"
                assert (await http.post(path)).status_code == 401
                response = await http.post(path, headers={"X-Admin-Token": "test-admin"})
                assert response.json() == {"owner": "pc", "phase": "ready", "epoch": grant["epoch"] + 1}
        await asyncio.wait_for(ready.wait(), timeout=3)
        phone.link = app.state.link
        state = phone.link.control.status()
        assert state["owner"] == "pc" and state["phase"] == "ready"
        assert state["epoch"] == grant["epoch"] + 1
        assert state["reconcile_from_epoch"] == grant["epoch"]
        assert Control(phone.link.directory / "control.db").status()["reconcile_from_epoch"] == grant["epoch"]

        returned = {"epoch": grant["epoch"], "events": [offline]}
        job = phone.call("/sync", returned)
        received = tmp_path / "received"
        phone.receive(job, received)
        with closing(sqlite3.connect(received / "mutsumi.db")) as replica:
            assert replica.execute("SELECT content FROM messages").fetchone()[0] == offline["body"]["text"]
        phone.commit(job)
        phone.commit(phone.call("/sync", returned))
        assert phone.call("/status")["owner"] == "pc"
        phone.call("/sync", {**returned, "events": [{**offline, "body": {**offline["body"], "text": "篡改内容"}}]}, status=409)
        assert memory.scalar("SELECT count(*) FROM messages") == 1
        assert memory.scalar("SELECT content FROM messages") == offline["body"]["text"]
        assert memory.scalar("SELECT content_hash FROM companion_imports") == digest(stable(offline["body"]))
        assert [row["id"] for row in phone.link.control.feed() if row["state"] == "done"] == [offline["id"]]


def test_cloud_pairs_and_revokes_independent_devices(make_link, memory, clock):
    link = make_link(cloud_brain_mode=True)
    channels = channels_for(link, memory)
    with admin_client(channels) as admin:
        phone = pair(link)
        uri = admin.post("/api/clients/pair", json={"address": "127.0.0.1", "role": "worker"}).json()["uri"]
        worker = pair(link, name="TTS", uri=uri)
        clock.wall += 3
        status = phone.call("/status")
        assert status["mode"] == "cloud_brain" and status["sync_required"] is False
        peers = admin.get("/api/clients/status").json()["peers"]
        first, second = peers
        assert first["device_id"] != second["device_id"]
        assert first["role"] == "client" and second["role"] == "worker"
        assert set(first) == {"device_id", "name", "role", "created_at", "last_seen"}
        assert first["last_seen"] == second["created_at"] + 3 and second["last_seen"] == second["created_at"]
        with pytest.raises(Conflict, match="云端大脑模式下不会交出总控"):
            link.begin("phone")
        assert admin.post("/api/clients/revoke", json={"device_id": first["device_id"]}).json()["peers"] == [second]
        phone.call("/status", status=403)
        assert worker.call("/status")["owner"] == "pc"
        assert admin.post("/api/clients/revoke", json={"device_id": first["device_id"]}).status_code == 409
        assert admin.post("/api/clients/revoke").json()["peers"] == []
        worker.call("/status", status=403)


async def test_cloud_snapshots_leave_pc_channels_open(make_link, memory, monkeypatch):
    link = make_link(cloud_brain_mode=True)
    channels = channels_for(link, memory)
    phone = pair(link)
    other = pair(link, name="Second phone")
    link.force_pc_takeover()
    offline = event("done")
    started = threading.Event()
    finish = threading.Event()
    manifest = link_module.manifest

    def slow_snapshot(*args):
        started.set()
        assert finish.wait(4)
        return manifest(*args)

    monkeypatch.setattr(link_module, "manifest", slow_snapshot)
    sync = asyncio.create_task(asyncio.to_thread(phone.call, "/sync", {"epoch": 0, "events": [offline]}))
    try:
        assert await asyncio.to_thread(started.wait, 2)
        assert await asyncio.wait_for(asyncio.to_thread(channels.acquire), timeout=1)
        channels.release()
        assert other.call("/status")["phase"] == "ready"
    finally:
        finish.set()
        job = await sync
    other_job = other.call("/sync", {})
    chunk = job["snapshot"]["files"]["mutsumi.db"]["parts"][0]
    assert digest(phone.call(f"/chunks/{chunk}")) == chunk
    phone.call("/commit", {"proof": other_job["proof"], "id": other_job["snapshot"]["id"]}, status=409)
    assert phone.commit(job) == other.commit(other_job) == {"epoch": 1, "owner": "pc"}
    assert link.control.status()["phase"] == "ready"


def test_legacy_peer_migration_preserves_authentication_and_single_pair_default(tmp_path, make_link):
    directory = tmp_path / "client-pair"
    directory.mkdir()
    token = "legacy-local-fixture"
    hashed = digest(token.encode())
    with closing(sqlite3.connect(directory / "control.db")) as db, db:
        db.execute("CREATE TABLE peers(token TEXT PRIMARY KEY, name TEXT NOT NULL)")
        db.execute("INSERT INTO peers VALUES(?,?)", (hashed, "Legacy"))
    link = make_link()
    Control(directory / "control.db")
    assert link.list_peers() == [
        {"device_id": hashed[:12], "name": "Legacy", "role": "client", "created_at": 0, "last_seen": 0},
    ]
    legacy = Client(link)
    legacy.token = token
    status = legacy.call("/status")
    assert status["mode"] == "local" and status["sync_required"] is True
    assert urlsplit(link.invite("127.0.0.1")).netloc == "reconnect"
    extra = pair(link, uri=link.invite("127.0.0.1", allow_additional=True))
    assert extra.call("/status")["owner"] == "pc"


def test_existing_https_acceptance(memory, tmp_path):
    memory.set_meta("memory_revision", "0")
    assert verify(tmp_path, tmp_path)["phone_messages_imported_once"] == 2


def test_napcat_status_uses_posix_launchers(tmp_path, monkeypatch):
    from app.admin import napcat_api

    monkeypatch.setattr(napcat_api, "IS_WINDOWS", False)
    monkeypatch.setattr(napcat_api, "_iter_candidate_dirs", lambda: [tmp_path])
    monkeypatch.setattr(napcat_api, "_port_open", lambda _: False)

    def forbid_windows_command(*args, **kwargs):
        pytest.fail(f"Windows command on POSIX: {args}")

    monkeypatch.setattr(napcat_api, "_run_quiet", forbid_windows_command)
    for name in ("launcher.bat", "QQ.exe", "NapCatWinBootMain.exe", "NapCatWinBootHook.dll", "napcat.mjs"):
        (tmp_path / name).touch()
    (tmp_path / "napcat.sh").touch()
    settings = Settings(_env_file=None, data_dir=tmp_path, napcat_path=str(tmp_path))
    result = napcat_api.status(SimpleNamespace(settings=settings, client=SimpleNamespace(connected=False)))
    assert result["processes"] == [] and result["napcatPids"] == []
    assert not result["shellReady"] and not result["qqFound"]
    assert result["detected"][0]["launch"] == str(tmp_path / "napcat.sh")
