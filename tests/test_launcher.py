from types import SimpleNamespace

import httpx

from scripts import launch


def configure(monkeypatch, tmp_path, *, existing):
    calls = {"browser": [], "processes": [], "health": 0}
    settings = SimpleNamespace(admin_host="127.0.0.1", admin_port=8080, admin_token="")
    monkeypatch.setattr("app.bootstrap.load_runtime_settings", lambda: settings)
    monkeypatch.setattr("scripts.start._port_in_use", lambda *args: False)
    monkeypatch.setattr(launch, "ROOT", tmp_path)
    monkeypatch.setattr(launch.webbrowser, "open", lambda *args, **kwargs: calls["browser"].append(args))

    class Client:
        def __init__(self, **kwargs):
            assert kwargs["trust_env"] is False

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def get(self, url):
            calls["health"] += 1
            if not existing and calls["health"] == 1:
                raise httpx.ConnectError("not started")
            return SimpleNamespace(status_code=200, json=lambda: {"onebotConnected": True})

        def post(self, *args, **kwargs):
            return SimpleNamespace(status_code=200)

    def start(args, **kwargs):
        calls["processes"].append((args, kwargs))
        return SimpleNamespace(poll=lambda: None)

    monkeypatch.setattr(httpx, "Client", Client)
    monkeypatch.setattr(launch.subprocess, "Popen", start)
    return calls


def test_existing_backend_opens_control_panel_without_second_service(monkeypatch, tmp_path):
    calls = configure(monkeypatch, tmp_path, existing=True)
    launch.launch()
    assert not calls["processes"] and len(calls["browser"]) == 1


def test_new_backend_has_no_console_and_logs_survive_launcher(monkeypatch, tmp_path):
    calls = configure(monkeypatch, tmp_path, existing=False)
    launch.launch()
    args, options = calls["processes"][0]
    assert args[-1] == "--no-browser"
    assert options["stdin"] == launch.subprocess.DEVNULL
    assert options["stderr"] == launch.subprocess.STDOUT
    assert options["creationflags"] & launch.subprocess.CREATE_NO_WINDOW
    assert (tmp_path / "data/logs/launcher.log").exists()
    assert len(calls["browser"]) == 1


def test_second_concurrent_launcher_does_not_start_another_service(monkeypatch, tmp_path):
    import msvcrt

    monkeypatch.setattr(launch, "ROOT", tmp_path)
    def locked(*args):
        raise OSError("locked")

    def duplicate():
        raise AssertionError("duplicate start")

    monkeypatch.setattr(msvcrt, "locking", locked)
    monkeypatch.setattr(launch, "launch", duplicate)
    launch.main()


def test_disconnected_qq_is_existing_backend_not_start_failure(monkeypatch, tmp_path):
    calls = configure(monkeypatch, tmp_path, existing=True)

    class Degraded:
        def __init__(self, **kwargs):
            pass
        def __enter__(self):
            return self
        def __exit__(self, *args):
            pass
        def get(self, url):
            return SimpleNamespace(status_code=503, json=lambda: {"status": "degraded", "onebotConnected": False})
        def post(self, *args, **kwargs):
            return SimpleNamespace(status_code=200)

    monkeypatch.setattr(httpx, "Client", Degraded)
    launch.launch()
    assert not calls["processes"] and len(calls["browser"]) == 1


def test_occupied_unresponsive_port_does_not_start_duplicate(monkeypatch, tmp_path):
    import pytest

    calls = configure(monkeypatch, tmp_path, existing=False)
    monkeypatch.setattr("scripts.start._port_in_use", lambda *args: True)
    with pytest.raises(RuntimeError, match="8080"):
        launch.launch()
    assert not calls["processes"]
