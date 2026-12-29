"""Restore only synthetic snapshots under tmp_path."""
import json
import shutil
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.admin.api import get_context
from app.admin.system_api import router
from app.config import Settings
from app.memory.backup import BackupManager
from app.memory.db import Database
from app.memory.inbox import Inbox
from app.memory.profile import ProfileStore
from app.memory.state import StateStore
from app.memory.store import MemoryStore
from app.qq.models import IncomingMessage
from app.restore import restore_stopped


@pytest.fixture
def backup(tmp_path):
    settings = Settings(_env_file=None, data_dir=tmp_path)
    with closing(Database(settings.db_path)) as db:
        manager = BackupManager(db=db, store=MemoryStore(db), profile=ProfileStore(db), state=StateStore(db),
                                backups_dir=settings.backups_dir, data_dir=tmp_path)
        db.set_meta("test", "old")
        material = tmp_path / "routine_schedule.json"
        material.write_text("old")
        snapshot = manager.backup()
        db.set_meta("test", "new")
        material.write_text("new")
        yield SimpleNamespace(settings=settings, db=db, manager=manager, path=snapshot, material=material)


def receive(db, mid):
    msg = IncomingMessage(mid, 1, 2, "private", f"synthetic {mid}", [], [], "test", 0)
    assert Inbox(db).receive(msg, "default")
    return msg


@pytest.mark.parametrize("step", ["first", "second", "reopen"])
def test_failed_merge_or_reopen_never_publishes_partial_restore(backup, monkeypatch, step):
    for mid in (1, 2):
        receive(backup.db, mid)
    backup.db.close()
    original_execute, original_reopen = Database.execute, Database.reopen
    faults = []

    def execute(self, sql, params=()):
        if step != "reopen" and "INTO inbox" in sql and ("synthetic 1" if step == "first" else "synthetic 2") in params:
            faults.append(step)
            raise OSError("synthetic input failure")
        return original_execute(self, sql, params)

    def reopen(self):
        if step == "reopen" and not faults:
            faults.append(step)
            raise OSError("synthetic reopen failure")
        original_reopen(self)

    monkeypatch.setattr(Database, "execute", execute)
    monkeypatch.setattr(Database, "reopen", reopen)
    result = restore_stopped(backup.settings, backup.path)
    assert faults == [step] and not result["ok"]
    with closing(Database(backup.settings.db_path)) as db:
        assert db.get_meta("test") == "new"
        assert db.scalar("SELECT count(*) FROM inbox WHERE state='pending'") == 2
    assert backup.material.read_text() == "new"


def test_sleeping_group_is_restored_once_and_completed_input_never_replayed(backup):
    msg = receive(backup.db, 1)
    msg.receipt_ids += receive(backup.db, 2).receipt_ids
    msg.text = "merged"
    Inbox(backup.db).defer_sleep(msg, "default")
    snapshot_with_queue = backup.manager.backup()
    backup.db.close()
    for _ in range(2):
        assert restore_stopped(backup.settings, backup.path)["ok"]
        with closing(Database(backup.settings.db_path)) as db:
            [(key, restored)] = Inbox(db).sleeping("default")
            assert restored.receipt_ids == msg.receipt_ids and restored.text == "merged"
            assert db.scalar("SELECT count(*) FROM inbox WHERE state='sleeping'") == 2
    with closing(Database(backup.settings.db_path)) as db:
        Inbox(db).finish(msg.receipt_ids, "complete")
        Inbox(db).finish_sleep(key)
    assert restore_stopped(backup.settings, snapshot_with_queue)["ok"]
    with closing(Database(backup.settings.db_path)) as db:
        assert not list(Inbox(db).sleeping("default"))


@pytest.mark.parametrize("removed", [".manifest.json", ".files.zip"])
def test_half_bundle_is_never_a_legacy_backup(backup, removed):
    backup.path.with_name(backup.path.name + removed).unlink()
    assert not backup.manager.list_backups()[0].completeBundle
    with pytest.raises(ValueError, match="配套"):
        backup.manager.check_restore(backup.path)


def test_restore_capability_and_legacy_confirmation(backup, monkeypatch):
    app = FastAPI()
    app.include_router(router)
    ctx = SimpleNamespace(settings=backup.settings, memory=SimpleNamespace(backup=backup.manager), _stopping=False)
    app.dependency_overrides[get_context] = lambda: ctx
    calls = []
    base = "/api/system/backups"
    payload = {"name": backup.path.name}
    with TestClient(app) as client:
        with monkeypatch.context() as mock:
            mock.setattr(backup.manager, "check_restore", lambda *_: pytest.fail("unexpected preflight"))
            assert not client.get(base).json()["canRestore"]
            assert client.post(base + "/restore", json=payload).status_code == 409
        app.state.request_restore = lambda path, scope: calls.append((path, scope))
        assert client.get(base).json()["canRestore"]
        assert client.post(base + "/restore", json={**payload, "databaseOnly": True}).status_code == 409
        assert not calls
        for suffix in (".manifest.json", ".files.zip"):
            backup.path.with_name(backup.path.name + suffix).unlink()
        assert client.get(base).json()["latest"]["bundleStatus"] == "database_only"
        assert client.post(base + "/restore", json=payload).status_code == 409
        assert not calls
        assert client.post(base + "/restore", json={**payload, "databaseOnly": True}).status_code == 200
        assert calls == [(backup.path, "database_only")]


def test_double_failure_requires_manual_recovery_and_reports_safety_snapshot(backup, monkeypatch):
    backup.db.close()

    def broken_reopen(self):
        raise OSError("synthetic failure")

    monkeypatch.setattr(Database, "reopen", broken_reopen)
    result = restore_stopped(backup.settings, backup.path)
    assert not result["ok"] and result["requiresManualRecovery"]
    safety = backup.settings.backups_dir / result["safetyBackup"]
    assert safety.exists() and safety.name in result["message"]
    assert backup.material.read_text() == "new"
    saved = backup.settings.data_dir / "restore-result.json"
    assert json.loads(saved.read_text(encoding="utf8")) == result


def test_scope_change_after_confirmation_aborts_before_replacement(backup):
    for suffix in (".manifest.json", ".files.zip"):
        backup.path.with_name(backup.path.name + suffix).unlink()
    with pytest.raises(ValueError, match="重新确认"):
        backup.manager.restore(backup.path, expected_bundle="complete")
    assert backup.db.get_meta("test") == "new" and backup.material.read_text() == "new"


def test_snapshot_pending_receipt_completed_since_backup_is_not_replayed(backup):
    msg = receive(backup.db, 3)
    snapshot = backup.manager.backup()
    Inbox(backup.db).finish(msg.receipt_ids, "complete")
    backup.manager.restore(snapshot, merge_inputs=True)
    assert backup.db.scalar("SELECT state FROM inbox") == "complete"


@pytest.mark.parametrize("fault", ["conversation", "overlap"])
def test_mismatched_sleeping_group_aborts_before_publication(backup, fault):
    inbox = Inbox(backup.db)
    msg = receive(backup.db, 4)
    other = receive(backup.db, 5)
    msg.receipt_ids += other.receipt_ids
    if fault == "conversation":
        msg.user_id += 1
    else:
        inbox.defer_sleep(other, "default")
    inbox.defer_sleep(msg, "default")
    with pytest.raises(ValueError, match="会话|重叠"):
        backup.manager.restore(backup.path, merge_inputs=True)
    assert backup.db.get_meta("test") == "new" and backup.material.read_text() == "new"


@pytest.mark.skipif(not shutil.which("node"), reason="Web contract needs Node.js")
def test_web_restore_and_delivery_requests():
    script = """
        import { api } from './src/api.js'
        globalThis.window = {location: {origin: 'http://localhost'}}
        globalThis.localStorage = {getItem: () => null}
        const calls = []
        globalThis.fetch = async (url, options) => {
          calls.push([options.method, url.pathname, JSON.parse(options.body ?? 'null')])
          return {ok: true, status: 204}
        }
        await api.system.backups()
        await api.system.restore('demo.db.gz')
        await api.system.restore('legacy.db.gz', true)
        await api.desk.acknowledgeDelivery(17)
        console.log(JSON.stringify(calls))
    """
    web = Path(__file__).resolve().parents[1] / "web"
    output = subprocess.check_output(["node", "--input-type=module", "-e", script], cwd=web, timeout=20)
    assert json.loads(output) == [
        ["GET", "/api/system/backups", None],
        ["POST", "/api/system/backups/restore", {"name": "demo.db.gz", "databaseOnly": False}],
        ["POST", "/api/system/backups/restore", {"name": "legacy.db.gz", "databaseOnly": True}],
        ["POST", "/api/desk/deliveries/17/ack", None],
    ]


@pytest.mark.parametrize("entry", ["source", pytest.param("windows", marks=pytest.mark.skipif(
    sys.platform != "win32", reason="Windows launcher uses msvcrt"))])
def test_launcher_restore_capabilities_before_serving(backup, tmp_path, monkeypatch, entry):
    import uvicorn

    from app import bootstrap, config, restore

    app = FastAPI()
    app.include_router(router)
    ctx = SimpleNamespace(settings=backup.settings, memory=SimpleNamespace(backup=backup.manager), _stopping=False)
    app.dependency_overrides[get_context] = lambda: ctx
    monkeypatch.chdir(tmp_path)
    monkeypatch.setitem(sys.modules, "app.main", SimpleNamespace(app=app, create_app=Mock()))
    monkeypatch.setattr(bootstrap, "load_runtime_settings", lambda *_: backup.settings)
    monkeypatch.setattr(config, "get_settings", Mock(return_value=backup.settings))
    backup.settings.admin_port = 0
    attempts = []

    def serve(server, **kwargs):
        assert server.config.app is app and not attempts
        with TestClient(app) as client:
            base = "/api/system/backups"
            assert client.get(base).json()["canRestore"] == (entry == "source")
            response = client.post(base + "/restore", json={"name": backup.path.name})
            assert response.status_code == (200 if entry == "source" else 409)
            assert server.should_exit == (entry == "source")
            attempts.append(entry)

    monkeypatch.setattr(uvicorn.Server, "run", serve)
    if entry == "windows":
        from clients.windows import launcher

        monkeypatch.setattr(launcher, "threading", SimpleNamespace(Thread=Mock()))
        monkeypatch.setattr(launcher, "os", SimpleNamespace(chdir=lambda _: None, environ={}))
        launcher.run(SimpleNamespace(profile=tmp_path, admin_port=0, port=0, smoke_result=tmp_path / "probe"))
    else:
        from scripts import cloud_gateway, start

        monkeypatch.setattr(start, "_port_in_use", lambda *_: False)
        monkeypatch.setattr(cloud_gateway, "cloud_mode_configured", lambda: False)
        monkeypatch.setattr(sys, "argv", ["start.py", "--no-browser"])
        failed = Mock(return_value={"requiresManualRecovery": True, "message": "synthetic rollback error"})
        monkeypatch.setattr(restore, "restore_stopped", failed)
        with pytest.raises(SystemExit, match="1"):
            start.main()
        failed.assert_called_once_with(backup.settings, backup.path, expected_bundle="complete")
        sys.modules["app.main"].create_app.assert_not_called()
    assert attempts == [entry]


@pytest.mark.parametrize("suffix", [".manifest.json", ".files.zip"])
def test_corrupt_sidecar_fails_preflight_and_offline_restore(backup, suffix):
    path = backup.path.with_name(backup.path.name + suffix)
    path.write_bytes(b"invalid")
    with pytest.raises(ValueError, match="损坏|哈希"):
        backup.manager.check_restore(backup.path)
    with pytest.raises(ValueError, match="损坏|哈希"):
        backup.manager.restore(backup.path, merge_inputs=True, expected_bundle="complete")
    assert backup.db.get_meta("test") == "new" and backup.material.read_text() == "new"


def test_completed_snapshot_receipt_wins_over_a_live_sleeping_copy(backup):
    msg = receive(backup.db, 6)
    inbox = Inbox(backup.db)
    inbox.finish(msg.receipt_ids, "complete")
    snapshot = backup.manager.backup()
    inbox.defer_sleep(msg, "default")
    backup.manager.restore(snapshot, merge_inputs=True)
    assert backup.db.scalar("SELECT state FROM inbox") == "complete"
    assert not list(inbox.sleeping("default"))
