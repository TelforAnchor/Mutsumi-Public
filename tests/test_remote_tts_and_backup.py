import asyncio
import base64
import gzip
import hashlib
import io
import json
import os
import sqlite3
import ssl
import threading
import time
import wave
from contextlib import closing, suppress
from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace
from urllib.parse import parse_qs, urlencode, urlsplit
from uuid import uuid4

import httpx
import pytest

from app.admin.clients_api import status as admin_status
from app.companion.delivery import send
from app.config import Settings
from app.core.ratelimit import DailyBudget
from app.llm.output import parse_reply
from app.memory.db import Database
from app.qq.sender import Recipient, Sender
from app.tts import TTSService
from app.tts_audio import prepare_audio
from clients.sync import link as link_module
from clients.sync.host import HostedChannels
from clients.sync.link import Link
from scripts import local_edge_worker
from scripts.local_edge_worker import PinnedClient, WorkerHTTPError, download_verified_backup, tts_loop


@pytest.fixture
def cloud(tmp_path):
    with closing(Database(tmp_path / "mutsumi.db")) as db:
        link = Link(tmp_path / "pair", tmp_path, "127.0.0.1", 0, cloud_brain_mode=True)
        try:
            settings = Settings(
                _env_file=None, data_dir=tmp_path, remote_tts_enabled=True, tts_enabled=False,
                cloud_brain_mode=True, qq_channel_enabled=False, client_channel_enabled=True,
                typing_ms_per_char_min=0, typing_ms_per_char_max=0, typing_delay_min_ms=0, typing_delay_max_ms=0,
                tts_ref_dir=str(tmp_path / "absent-refs"), remote_tts_timeout_seconds=3,
            )
            stack = SimpleNamespace(db=db, world_id="default", scheduler=SimpleNamespace())
            sender = Sender(None, settings, DailyBudget(tmp_path / "budget.json", 100), db)
            context = SimpleNamespace(memory=stack, sender=sender, settings=settings)
            tts = TTSService(db, settings, remote_bridge=link)
            yield SimpleNamespace(link=link, db=db, context=context, tts=tts)
        finally:
            if link.worker.is_alive():
                link.close()


@pytest.fixture
def pcm_wav():
    target = io.BytesIO()
    with wave.open(target, "wb") as writer:
        writer.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
        writer.writeframes(b"\x80\x01" * 3200)
    return target.getvalue()


def pair(link, role):
    client = PinnedClient.pair(link.invite("127.0.0.1", role=role), role)
    link.approve()
    return client


def get(client, path):
    with client.request("GET", path) as response:
        return response.read()


async def wait_for_long_poll(link):
    async with asyncio.timeout(2):
        while not link.worker_online(now=time.monotonic() + 36):
            await asyncio.sleep(0.01)


async def deliver(cloud):
    context = cloud.context
    return await send(
        sender=context.sender, recipient=Recipient(user_id=1), stack=context.memory, settings=context.settings,
        tts=cloud.tts, now=datetime.now(UTC),
        reply=parse_reply('{"delivery_channel":"voice","text":"晚安。","emotion":"calm"}'),
    )


def test_worker_routes_require_worker_role(cloud):
    phone = pair(cloud.link, "client")
    for method, path, body in (
        ("POST", "/worker/tts/poll", {"wait": 0}),
        ("POST", "/worker/tts/result", {"id": "missing", "ok": False}),
        ("GET", "/worker/backup/db", None),
    ):
        with pytest.raises(WorkerHTTPError, match="仅限本地外设桥接节点访问") as error, phone.request(method, path, body):
            pytest.fail("client reached a worker route")
        assert error.value.status == 403
    assert not cloud.link.worker_online()


def test_wrong_certificate_pin_is_rejected_before_pairing(cloud):
    invite = cloud.link.invite("127.0.0.1", role="worker")
    other_pin = "0" * 64 if cloud.link.pin != "0" * 64 else "1" * 64
    with pytest.raises(ssl.SSLCertVerificationError, match="指纹不匹配"):
        PinnedClient.pair(invite.replace(cloud.link.pin, other_pin), "wrong pin")
    assert cloud.link.pending is None
    assert PinnedClient.pair(invite, "correct pin").token


async def test_offline_tts_does_not_wait_for_worker(cloud):
    worker = pair(cloud.link, "worker")
    assert get(worker, "/worker/backup/db")
    assert not admin_status(cloud.context)["tts_worker_online"]
    assert not cloud.tts.enabled
    assert cloud.tts.status()["remoteBridgeEnabled"]
    assert not cloud.tts.status()["remoteWorkerOnline"]
    started = time.monotonic()
    assert cloud.link.request_remote_tts("晚安。") == (False, b"", "no_remote_tts_worker")
    result = await asyncio.wait_for(cloud.tts.synthesize("晚安。"), timeout=1)
    assert not result.ok
    assert time.monotonic() - started < 1


async def test_worker_synthesizes_and_delivers_wav_to_companion(cloud, tmp_path, pcm_wav):
    phone, worker = pair(cloud.link, "client"), pair(cloud.link, "worker")
    cloud.context.channels = HostedChannels(cloud.context, cloud.link)
    ref = tmp_path / "local-refs" / "reference.wav"
    ref.parent.mkdir()
    ref.write_bytes(pcm_wav)
    settings = Settings(
        _env_file=None, data_dir=tmp_path, tts_ref_dir=str(ref.parent),
        tts_api_url="http://127.0.0.1:9880", tts_on_demand=False, tts_enabled=True,
    )
    seen = []

    def local_sovits(request):
        assert request.url.path == "/tts"
        seen.append(json.loads(request.content))
        return httpx.Response(200, content=pcm_wav)

    service = TTSService(cloud.db, settings, transport=httpx.MockTransport(local_sovits))
    worker_task = asyncio.create_task(tts_loop(worker, service))
    try:
        await wait_for_long_poll(cloud.link)
        assert await asyncio.wait_for(asyncio.to_thread(get, phone, "/status"), 2)
        ident = str(uuid4())
        body = {"role": "user", "text": "晚安。", "scene": "remote", "at": int(time.time())}
        assert await asyncio.wait_for(asyncio.to_thread(phone.post, "/input", {"id": ident, "body": body}), 2) == {"ok": True}
        events = await asyncio.wait_for(asyncio.to_thread(get, phone, "/events"), 2)
        assert json.loads(events)["events"][0]["id"] == ident
        assert cloud.tts.enabled and cloud.tts.port_open()
        assert cloud.tts.status()["remoteWorkerOnline"]
        assert admin_status(cloud.context)["tts_worker_online"]
        assert cloud.tts.ref_audio("calm") is None

        expected = prepare_audio(pcm_wav, padding_seconds=settings.tts_padding_seconds)
        synthesis = await cloud.tts.synthesize("（小声说）晚安")
        assert synthesis.ok and synthesis.audio == expected
        result = await deliver(cloud)
        assert (result.actual, result.status, result.delivered) == ("voice", "confirmed", ["晚安。"])
        events = json.loads(await asyncio.to_thread(get, phone, "/events"))["events"]
        assert events[-1]["body"]["role"] == "assistant"
        voice = events[-1]["body"]["voice"]
        assert await asyncio.to_thread(get, phone, f"/voice/{voice}") == expected
        assert [payload["text"] for payload in seen] == ["晚安。", "晚安。"]
        assert all(payload["ref_audio_path"] == str(ref) for payload in seen)
        assert cloud.tts.stats == {"ok": 2, "failed": 0}
    finally:
        worker_task.cancel()
        with suppress(asyncio.CancelledError):
            await worker_task
        await asyncio.to_thread(cloud.link.close)


@pytest.mark.parametrize("mode", ["worker_error", "timeout", "bad_wav"])
async def test_failed_worker_delivery_falls_back_to_text(cloud, mode):
    phone, worker = pair(cloud.link, "client"), pair(cloud.link, "worker")
    cloud.context.channels = HostedChannels(cloud.context, cloud.link)
    if mode == "timeout":
        cloud.tts.settings = cloud.context.settings.model_copy(update={"remote_tts_timeout_seconds": 0.3})

    poll = asyncio.create_task(asyncio.to_thread(worker.post, "/worker/tts/poll", {"wait": 3}))
    await wait_for_long_poll(cloud.link)
    delivery = asyncio.create_task(deliver(cloud))
    job = (await asyncio.wait_for(poll, 2))["job"]
    assert (job["text"], job["emotion"]) == ("晚安。", "calm")
    if mode == "worker_error":
        assert await asyncio.to_thread(worker.post, "/worker/tts/result", {
            "id": job["id"], "ok": False, "error": "worker_error",
        }) == {"ok": True}
    elif mode == "bad_wav":
        assert await asyncio.to_thread(worker.post, "/worker/tts/result", {
            "id": job["id"], "ok": True, "audio_b64": base64.b64encode(b"RIFF\x04\0\0\0WAVE").decode(),
        }) == {"ok": True}
    result = await asyncio.wait_for(delivery, 4)
    assert (result.actual, result.status, result.fallback_reason) == ("text", "confirmed", "synthesis_failed")
    assert result.delivered == ["晚安。"]
    event = json.loads(await asyncio.to_thread(get, phone, "/events"))["events"][-1]["body"]
    assert event["text"] == "晚安。" and "voice" not in event
    status = cloud.tts.status()
    assert status["stats"] == {"ok": 0, "failed": 1}
    assert {"worker_error": "worker_error", "timeout": "remote_tts_timeout", "bad_wav": "WAV"}[mode] in status["lastError"]
    with pytest.raises(WorkerHTTPError) as error:
        await asyncio.to_thread(worker.post, "/worker/tts/result", {"id": job["id"], "ok": False})
    assert error.value.status == 409


async def test_close_wakes_poll_and_synthesis_waiters(cloud):
    worker = pair(cloud.link, "worker")
    poll = asyncio.create_task(asyncio.to_thread(worker.post, "/worker/tts/poll", {"wait": 25}))
    await wait_for_long_poll(cloud.link)
    result = asyncio.create_task(asyncio.to_thread(cloud.link.request_remote_tts, "晚安。"))
    assert (await asyncio.wait_for(poll, 2))["job"]["text"] == "晚安。"
    poll = asyncio.create_task(asyncio.to_thread(worker.post, "/worker/tts/poll", {"wait": 25}))
    await wait_for_long_poll(cloud.link)
    await asyncio.wait_for(asyncio.to_thread(cloud.link.close), 2)
    assert await asyncio.wait_for(poll, 2) == {"job": None}
    assert await asyncio.wait_for(result, 2) == (False, b"", "remote_tts_closed")
    assert not cloud.link.worker_online()


def test_online_backup_verifies_and_rotates_without_overwriting_bad_download(cloud, tmp_path, monkeypatch):
    worker = pair(cloud.link, "worker")
    cloud.db.set_meta("backup_committed", "保留")
    backups = tmp_path / "backups"
    backups.mkdir()
    older, newer = (backups / f"mutsumi-cloud-2000010{day}-000000.db" for day in (1, 2))
    for path in (older, newer, backups / "unrelated.db"):
        path.write_bytes(b"keep or rotate")

    with closing(sqlite3.connect(cloud.db.path)) as writer:
        writer.execute("BEGIN IMMEDIATE")
        writer.execute("INSERT INTO meta(key, value) VALUES('backup_uncommitted', '不能进入备份')")
        final = download_verified_backup(worker, backups, keep=2)
        writer.rollback()
    with closing(sqlite3.connect(final)) as snapshot:
        assert snapshot.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        assert snapshot.execute("SELECT value FROM meta WHERE key='backup_committed'").fetchone() == ("保留",)
        assert snapshot.execute("SELECT value FROM meta WHERE key='backup_uncommitted'").fetchone() is None
    assert not older.exists()
    assert newer.exists() and (backups / "unrelated.db").exists()
    before = {path.name: path.read_bytes() for path in backups.iterdir()}

    with worker.request("GET", "/worker/backup/db") as response:
        assert response.getheader("Content-Type") == "application/gzip"
        raw = gzip.decompress(response.read())
        assert len(raw) == int(response.getheader("X-Backup-Raw-Bytes"))
        assert hashlib.sha256(raw).hexdigest() == response.getheader("X-Backup-Sha256")

    original = cloud.link._export_backup

    def bad_sha():
        response = original()
        return replace(response, headers={**response.headers, "X-Backup-Sha256": "0" * 64})

    monkeypatch.setattr(cloud.link, "_export_backup", bad_sha)
    with pytest.raises(ValueError, match="SHA-256"):
        download_verified_backup(worker, backups, keep=1)
    assert {path.name: path.read_bytes() for path in backups.iterdir()} == before

    def corrupt_db():
        raw = b"not a SQLite database"
        return link_module.BackupResponse(gzip.compress(raw), {
            "Content-Type": "application/gzip",
            "X-Backup-Sha256": hashlib.sha256(raw).hexdigest(),
            "X-Backup-Raw-Bytes": str(len(raw)),
        })

    monkeypatch.setattr(cloud.link, "_export_backup", corrupt_db)
    with pytest.raises(sqlite3.DatabaseError):
        download_verified_backup(worker, backups, keep=1)
    assert {path.name: path.read_bytes() for path in backups.iterdir()} == before


async def test_backup_export_does_not_block_chat_status(cloud, monkeypatch):
    phone, worker = pair(cloud.link, "client"), pair(cloud.link, "worker")
    started, release = threading.Event(), threading.Event()
    original = link_module.clone_db

    def slow_clone(*args):
        started.set()
        assert release.wait(5)
        original(*args)

    monkeypatch.setattr(link_module, "clone_db", slow_clone)
    backup = asyncio.create_task(asyncio.to_thread(get, worker, "/worker/backup/db"))
    try:
        assert await asyncio.to_thread(started.wait, 2)
        status = await asyncio.wait_for(asyncio.to_thread(get, phone, "/status"), 2)
        assert json.loads(status)["owner"] == "pc"
    finally:
        release.set()
        assert gzip.decompress(await asyncio.wait_for(backup, 2)).startswith(b"SQLite format 3")


def test_mirror_routes_require_worker_role(cloud):
    phone = pair(cloud.link, "client")
    for path in ("/worker/backup/manifest", "/worker/backup/file?path=client-pair%2Flocal.key"):
        with pytest.raises(WorkerHTTPError) as error:
            get(phone, path)
        assert error.value.status == 403


def test_mirror_file_routes_reject_paths_outside_allowlist(cloud):
    worker = pair(cloud.link, "worker")
    paths = (
        "../secret", "/etc/passwd", "client-pair/../mutsumi.db", "logs/app.log", "chunks/xxx",
        "media/../mutsumi.db", "media/chunks/picture.png", "video/upload.part", "media/partial.part/image.png",
        "media\\photo.png", "media/photo.png\0", "C:/windows/system.ini", "", "client-pair/control.db-wal",
    )
    for query in ("", "path=client-pair/local.crt&path=client-pair/local.key", *(urlencode({"path": p}) for p in paths)):
        with pytest.raises(WorkerHTTPError) as error:
            get(worker, f"/worker/backup/file?{query}")
        assert error.value.status in (403, 404, 409)


def test_mirror_sync_is_incremental_and_snapshots_live_control_db(cloud, tmp_path, monkeypatch):
    worker = pair(cloud.link, "worker")
    data = cloud.link.data
    originals = {
        "media/album/合照 + #1.png": b"photo",
        "archives/raw/message.txt": b"archive",
        "owner-binding.json": b'{"peer_id":1}',
        "routine_schedule.json": b"{}",
        "companion-stage.html": b"<html></html>",
        "stickers/empty.png": b"",
        "video/clip.mp4": b"video",
    }
    excluded = ("media/upload.part", "logs/app.log", "chunks/xxx", "media/cache.part/hidden")
    for relative, content in {**originals, **dict.fromkeys(excluded, b"private")}.items():
        path = data / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    originals.update({
        f"client-pair/{name}": (cloud.link.directory / name).read_bytes()
        for name in ("local.crt", "local.key")
    })
    paths = sorted([*originals, "client-pair/control.db"])
    mirror = tmp_path / "mirror"
    downloads = []
    request = worker.request

    def track_downloads(method, path, **kwargs):
        url = urlsplit(path)
        if url.path == "/worker/backup/file":
            downloads.append(parse_qs(url.query)["path"][0])
        return request(method, path, **kwargs)

    monkeypatch.setattr(worker, "request", track_downloads)
    with closing(sqlite3.connect(cloud.link.control.file)) as writer:
        assert writer.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",)
        writer.execute("CREATE TABLE mirror_test (value TEXT)")
        writer.execute("INSERT INTO mirror_test VALUES ('committed in WAL')")
        writer.commit()
        writer.execute("INSERT INTO mirror_test VALUES ('uncommitted')")
        manifest = json.loads(get(worker, "/worker/backup/manifest"))
        assert [entry["path"] for entry in manifest["files"]] == paths
        assert local_edge_worker.sync_cloud_mirror(worker, mirror) == {
            "total": len(paths), "downloaded": len(paths), "skipped": 0,
        }
        assert downloads == paths
        with closing(sqlite3.connect(mirror / "client-pair/control.db")) as snapshot:
            assert snapshot.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
            assert snapshot.execute("SELECT value FROM mirror_test").fetchall() == [("committed in WAL",)]
            assert snapshot.execute("SELECT role FROM peers").fetchall() == [("worker",)]
        writer.rollback()

    for relative, content in originals.items():
        assert (mirror / relative).read_bytes() == content
    key = mirror / "client-pair/local.key"
    if os.name == "posix":
        assert key.stat().st_mode & 0o777 == 0o600
        key.chmod(0o644)

    downloads.clear()
    assert local_edge_worker.sync_cloud_mirror(worker, mirror) == {
        "total": len(paths), "downloaded": 0, "skipped": len(paths),
    }
    assert downloads == []
    if os.name == "posix":
        assert key.stat().st_mode & 0o777 == 0o600

    added = "media/album/新合照.png"
    (data / added).write_bytes(b"new picture")
    assert local_edge_worker.sync_cloud_mirror(worker, mirror) == {
        "total": len(paths) + 1, "downloaded": 1, "skipped": len(paths),
    }
    assert downloads == [added]
    assert (mirror / added).read_bytes() == b"new picture"


@pytest.mark.parametrize("tamper", ["body", "sha256", "size", "sqlite"])
def test_mirror_sync_preserves_files_on_invalid_download(cloud, tmp_path, monkeypatch, tamper):
    worker = pair(cloud.link, "worker")
    relative = "owner-binding.json" if tamper != "sqlite" else "client-pair/control.db"
    mirror = tmp_path / "mirror"
    target = mirror / relative
    source = cloud.link.data / "owner-binding.json"
    source.write_bytes(b"original")
    local_edge_worker.sync_cloud_mirror(worker, mirror)
    before = target.read_bytes()
    source.write_bytes(b"changed!")
    if tamper == "sqlite":
        with cloud.link.control.transaction() as db:
            db.execute("UPDATE peers SET name='renamed'")

    export = cloud.link._export_mirror_file

    def edited_response(path):
        response = export(path)
        if path != relative:
            return response
        if tamper == "body":
            return replace(response, content=b"x" * len(response.content))
        if tamper == "sha256":
            return replace(response, headers={**response.headers, "X-Backup-Sha256": "0" * 64})
        if tamper == "size":
            return replace(response, headers={**response.headers, "X-Backup-Raw-Bytes": "1"})
        raw = b"invalid SQLite snapshot"
        return replace(response, content=raw, headers={
            **response.headers, "X-Backup-Sha256": hashlib.sha256(raw).hexdigest(),
            "X-Backup-Raw-Bytes": str(len(raw)),
        })

    monkeypatch.setattr(cloud.link, "_export_mirror_file", edited_response)
    with pytest.raises((ValueError, sqlite3.DatabaseError)):
        local_edge_worker.sync_cloud_mirror(worker, mirror)
    assert target.read_bytes() == before
    assert not list(mirror.rglob("*.part"))


def test_mirror_sync_rejects_escaping_manifest_paths(cloud, tmp_path, monkeypatch):
    worker = pair(cloud.link, "worker")
    mirror = tmp_path / "mirror"
    escape = tmp_path / "escape"
    for relative in ("../escape", str(escape), "media/../../escape", "media\\..\\..\\escape", "media/x\0y"):
        entry = {"path": relative, "size": 0, "sha256": hashlib.sha256(b"").hexdigest()}
        monkeypatch.setattr(cloud.link, "_mirror_manifest", lambda entry=entry: {"files": [entry]})
        with pytest.raises(ValueError, match="路径"):
            local_edge_worker.sync_cloud_mirror(worker, mirror)
    assert not mirror.exists()
    assert not escape.exists()


async def test_backup_loop_publishes_verified_latest_mirror(cloud, tmp_path, monkeypatch):
    worker = pair(cloud.link, "worker")
    (cloud.link.data / "owner-binding.json").write_bytes(b"{}")
    backups = tmp_path / "backups"
    published = threading.Event()
    sync = local_edge_worker._mirror_latest_backup

    def notify_synced(*args):
        stats = sync(*args)
        published.set()
        return stats

    monkeypatch.setattr(local_edge_worker, "_mirror_latest_backup", notify_synced)
    task = asyncio.create_task(local_edge_worker.backup_loop(worker, backups, interval=3600, keep=14))
    try:
        assert await asyncio.to_thread(published.wait, 5)
        (rolling,) = backups.glob("mutsumi-cloud-*.db")
        mirror = backups / "latest-mirror"
        assert (mirror / "mutsumi.db").read_bytes() == rolling.read_bytes()
        assert (mirror / "owner-binding.json").read_bytes() == b"{}"
        assert (mirror / "client-pair/control.db").is_file()
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task


def test_large_mirror_and_db_are_streamed(cloud, tmp_path, monkeypatch):
    from scripts.local_edge_worker import sync_cloud_mirror
    worker = pair(cloud.link, "worker")
    path = cloud.link.data / "media" / "video.mp4"
    path.parent.mkdir(exist_ok=True)
    with path.open("wb") as output:
        output.truncate(129 * 1024**2)
    def forbidden(*args, **kwargs):
        raise AssertionError("whole-file compression")
    monkeypatch.setattr(gzip, "compress", forbidden)
    download_verified_backup(worker, tmp_path / "copies", keep=1)
    sync_cloud_mirror(worker, tmp_path / "mirror")
    assert (tmp_path / "mirror/media/video.mp4").stat().st_size == path.stat().st_size


def test_snapshot_refuses_low_disk_releases_slot(cloud, monkeypatch):
    from types import SimpleNamespace

    from app.memory import backup
    with monkeypatch.context() as m:
        m.setattr(backup.shutil, "disk_usage", lambda _: SimpleNamespace(free=0))
        with pytest.raises(OSError):
            cloud.link._export_backup()
    stream = cloud.link._export_backup()
    with stream.resources:
        assert stream.file.read(6) == b"SQLite"
        with pytest.raises(link_module.Conflict):
            cloud.link._export_backup()


def test_restart_respects_backup_interval_only_after_publish(tmp_path, monkeypatch):
    mirror = tmp_path / "latest-mirror"
    mirror.mkdir()
    (tmp_path / "mutsumi-cloud-20261212-012030.db").write_bytes(b"copy")
    assert local_edge_worker._startup_delay(tmp_path, 3600) == 0
    (mirror / "mutsumi.db").write_bytes(b"published")
    stamp = (mirror / "mutsumi.db").stat().st_mtime
    monkeypatch.setattr(local_edge_worker.time, "time", lambda: stamp - .015)
    assert local_edge_worker._startup_delay(tmp_path, 3600) == 3600
    monkeypatch.setattr(local_edge_worker.time, "time", lambda: stamp + 3900)
    assert local_edge_worker._startup_delay(tmp_path, 3600) == 0



def test_worker_remains_online_while_inflight_tts_cold_starts(cloud):
    worker = pair(cloud.link, "worker")
    assert worker.post("/worker/tts/poll", {"wait": 0}) == {"job": None}
    device_id = next(iter(cloud.link._tts_workers))
    now = time.monotonic()
    cloud.link._tts_workers[device_id].last_seen = now - (link_module.WORKER_ONLINE_SECONDS + 20.0)
    assert not cloud.link.worker_online(now=now)
    cloud.link._tts_jobs["cold-job"] = link_module.RemoteTTSJob("嗯，听到了。", "calm", now + 60.0, worker=device_id)
    try:
        assert cloud.link.worker_online(now=now)
    finally:
        cloud.link._tts_jobs.pop("cold-job", None)


async def test_watch_video_plays_only_confirmed_current_voice(cloud, tmp_path, pcm_wav):
    from unittest.mock import Mock

    from app.voice_policy import VoicePreferences

    context = cloud.context
    context.channels = HostedChannels(context, cloud.link)
    settings = context.settings
    settings.companion_watch_enabled = True
    settings.companion_watch_activity = "video"
    settings.tts_auto_normal_percent = 0
    worker = pair(cloud.link, "worker")
    recipient = Recipient(user_id=1)
    pref = VoicePreferences(cloud.db, "default", recipient.conversation_id)
    pref.save({**pref.state(), "last_success": datetime.now(UTC).timestamp()})
    ref = tmp_path / "watch-refs" / "reference.wav"
    ref.parent.mkdir()
    ref.write_bytes(pcm_wav)
    local = Settings(_env_file=None, data_dir=tmp_path, tts_ref_dir=str(ref.parent),
                     tts_enabled=True, companion_watch_enabled=True, companion_watch_activity="video")
    # A longer second sentence must clear the real duration check as well.
    from app.tts_audio import read_wav, write_wav
    sample = read_wav(pcm_wav)
    longer = write_wav(sample, sample.frames * 3)
    service = TTSService(cloud.db, local, transport=httpx.MockTransport(
        lambda req: httpx.Response(200, content=longer)))
    service.play_video = Mock()
    task = asyncio.create_task(tts_loop(worker, service))

    async def dialogue(event=None):
        return await send(sender=context.sender, recipient=recipient, stack=context.memory,
                          settings=settings, tts=cloud.tts, now=datetime.now(UTC), event=event,
                          reply=parse_reply('{"delivery_channel":"text","text":"刚才那一段。"}'))

    try:
        await wait_for_long_poll(cloud.link)
        for n in (1, 2):
            result = await dialogue()
            assert (result.actual, result.status, result.selection_reason) == ("voice", "confirmed", "watch_video")
            async with asyncio.timeout(2):
                while service.play_video.call_count < n:
                    await asyncio.sleep(.01)
        last = cloud.tts.watch_status()["last"]
        assert all(last[k] >= 0 for k in ("queueMs", "bridgeMs", "workerMs", "inferenceMs", "elapsedMs"))
        assert "playback" not in last
        assert pref.state()["mode"] == "auto"
        settings.companion_watch_autoplay = False
        assert (await dialogue()).actual == "voice"
        settings.companion_watch_autoplay = True

        def interrupted(name, **kw):
            if name == "tts_result":
                cloud.tts.interrupt_video()

        assert (await dialogue(interrupted)).status == "cancelled"
        pref.set_enabled(False)
        assert (await dialogue()).actual == "text"
        assert service.play_video.call_count == 2
        assert cloud.tts.stats["ok"] == 4
        pref.set_enabled(True)
        phone = pair(cloud.link, "client")
        head = "刚才窗边的那个人回头了。"
        tail = "你看，他把没用完的那张车票夹进书里了。"
        key = str(uuid4())
        release = time.monotonic()
        service.remember_watch_input(key, release)
        # As soon as the first receipt arrives, simulate another F8 press on the PC.
        service.play_video.side_effect = lambda *args: service.interrupt_video()
        result = await send(sender=context.sender, recipient=recipient, stack=context.memory,
                            settings=settings, tts=cloud.tts, now=datetime.now(UTC), watch_input=key,
                            reply=parse_reply(json.dumps({"text": head + tail, "action": "抬头"})))
        assert result.actual == "voice" and result.delivered == [head, tail] and result.first_voice_ms is not None
        await wait_for_long_poll(cloud.link)
        assert service.play_video.call_count == 3 and service.play_video.call_args.args[1] == release
        events = json.loads(await asyncio.to_thread(get, phone, "/events"))["events"]
        first, second = [e["body"] for e in events[-2:]]
        assert first["voice_text"] == head and second["voice_text"] == tail
        assert first["cue"]["action"] and "cue" not in second
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task
        await asyncio.to_thread(cloud.link.close)
