from types import SimpleNamespace

from app.core import log_console


def test_log_console_only_tails_logs_and_reuses_open_window(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(log_console, "_process", None)
    (tmp_path / "logs").mkdir()
    (tmp_path / "logs/launcher.log").write_text("stale")

    def start(args, **kwargs):
        calls.append((args, kwargs))
        return SimpleNamespace(poll=lambda: None)

    monkeypatch.setattr(log_console.subprocess, "Popen", start)
    assert not log_console.open_console(tmp_path)["reused"]
    assert log_console.open_console(tmp_path)["reused"]
    assert len(calls) == 1
    args, kwargs = calls[0]
    assert "view-logs.ps1" in args[args.index("-File") + 1]
    assert args[args.index("-LogPath") + 1] == str(tmp_path / "logs/mutsumi.log")
    assert "start.py" not in " ".join(args)
    assert kwargs["creationflags"] == log_console.subprocess.CREATE_NEW_CONSOLE


def test_follower_handles_partial_utf8_truncation_and_rotation(tmp_path):
    from scripts.follow_log import lines

    path = tmp_path / "active.log"
    first = "第一行".encode()
    path.write_bytes(b"old\n" * 100 + first[:2])
    reader = lines(path, 0)
    assert [next(reader) for _ in range(80)] == ["old"] * 80
    with path.open("ab") as stream:
        stream.write(first[2:] + b"\n")
    assert next(reader) == "第一行"
    path.write_bytes(b"short\n")
    assert next(reader) == "short"
    path.rename(tmp_path / "active.log.1")
    path.write_bytes(b"new file, longer than old\n")
    assert next(reader) == "new file, longer than old"


def test_web_console_endpoint_uses_only_configured_logs(monkeypatch, tmp_path):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.admin.api import get_context
    from app.admin.system_api import router

    paths = []
    monkeypatch.setattr(log_console, "open_console", lambda path: paths.append(path) or {"ok": True})
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_context] = lambda: SimpleNamespace(settings=SimpleNamespace(data_dir=tmp_path, admin_token=""))
    with TestClient(app) as client:
        result = client.post("/api/system/console")
    assert result.status_code == 200 and paths == [tmp_path]
