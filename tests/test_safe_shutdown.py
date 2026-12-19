from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.admin.api import get_context
from app.admin.system_api import router


def test_shutdown_uses_launcher_hook_after_response():
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_context] = lambda: SimpleNamespace(_stopping=False, settings=SimpleNamespace(admin_token="test-token"))
    calls = []
    app.state.request_exit = lambda: calls.append("graceful_exit")
    with TestClient(app, headers={"X-Admin-Token": "test-token"}) as client:
        assert client.post("/api/system/shutdown").json()["ok"]
    assert calls == ["graceful_exit"]


def test_shutdown_without_supported_launcher_does_not_kill_process():
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_context] = lambda: SimpleNamespace(_stopping=False, settings=SimpleNamespace(admin_token="test-token"))
    with TestClient(app, headers={"X-Admin-Token": "test-token"}) as client:
        assert client.post("/api/system/shutdown").status_code == 409
