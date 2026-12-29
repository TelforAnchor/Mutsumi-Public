from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.admin.api import get_context, register_admin_routes

URL = "/api/system/audit"
CATALOG = {
    "baseline": "test", "instructions": "review", "modules": {"A": {"name": "example", "entry": "settings"}},
    "requirements": [dict(id=i, group="A", title=i, category="当前", goal="goal", test="steps", verify="expect")
                     for i in ["A01", "A02"]],
    "scenarios": [dict(id="X01", title="flow", steps="go", verify="ok", ids=["A01", "A02"])],
}
SAMPLE = dict(id="A01", status="隔离验证通过", target="test", evidence="observed", gap="", next="")


@pytest.fixture
def client(tmp_path):
    app = FastAPI()
    register_admin_routes(app)
    settings = SimpleNamespace(data_dir=tmp_path, admin_token="test-only")
    app.dependency_overrides[get_context] = lambda: SimpleNamespace(settings=settings)
    with TestClient(app, headers={"X-Admin-Token": settings.admin_token}) as http:
        yield http


def test_private_access_and_empty_install(client, tmp_path):
    assert client.get(URL, headers={"X-Admin-Token": ""}).status_code == 401
    assert client.put(URL, headers={"X-Admin-Token": "other"}, json={"revision": 0}).status_code == 401
    result = client.get(URL)
    assert "no-store" in result.headers["cache-control"]
    assert result.json()["revision"] == 0 and not list(tmp_path.iterdir())
    assert client.put(URL, json=dict(revision=0, results=[SAMPLE])).status_code == 422


def test_incremental_update_revision_blank_and_undo(client, tmp_path):
    assert client.put(URL, json=dict(revision=0, catalog=CATALOG, results=[SAMPLE])).status_code == 200
    blank = dict(SAMPLE, status="未核对", target="", evidence="")
    update = dict(revision=1, results=[blank, dict(SAMPLE, id="A02")])
    data = client.put(URL, json=update).json()
    assert data["results"][0] == SAMPLE and len(data["results"]) == 2 and data["canUndo"]
    assert client.put(URL, json=update).status_code == 409
    assert client.get(URL).json() == data
    assert client.put(URL, json=dict(revision=2, undo=True)).json()["results"] == [SAMPLE]
    assert client.put(URL, json=dict(revision=3, undo=True)).status_code == 409
    assert [p.name for p in tmp_path.iterdir()] == ["requirement-audit.sqlite3"]


@pytest.mark.parametrize("bad", [
    {"id": "X99"}, {"id": "A01"}, {"status": "随便通过"}, {"target": " "},
    {"evidence": "", "gap": "no evidence"}, {"next": 1}, {"extra": "unwanted"},
])
def test_reject_batch_atomically(client, bad):
    before = client.put(URL, json=dict(revision=0, catalog=CATALOG)).json()
    update = dict(SAMPLE, id="A02")
    update.update(bad)
    assert client.put(URL, json=dict(revision=1, results=[SAMPLE, update])).status_code == 422
    assert client.get(URL).json() == before


def test_protect_existing_ids_and_scenario_links(client):
    before = client.put(URL, json=dict(revision=0, catalog=CATALOG)).json()
    replacement = dict(CATALOG, requirements=CATALOG["requirements"][:1])
    assert client.put(URL, json=dict(revision=1, catalog=replacement)).status_code == 422
    replacement["scenarios"] = []
    assert client.put(URL, json=dict(revision=1, catalog=replacement)).status_code == 409
    assert client.get(URL).json() == before


def test_gateway_audit_stays_on_pc(tmp_path):
    from scripts.cloud_gateway import create_gateway_app

    runtime = SimpleNamespace(settings=SimpleNamespace(data_dir=tmp_path, onebot_reverse_path="/ws/onebot"))
    app = create_gateway_app(runtime)
    http = TestClient(app, base_url="http://127.0.0.1:8080", client=("127.0.0.1", 50000))
    change = dict(revision=0, catalog=CATALOG, results=[SAMPLE])
    assert http.get(URL, headers={"host": "not-local.invalid"}).status_code == 403
    assert http.put(URL, json=change, headers={"origin": "https://not-local.invalid"}).status_code == 403
    assert http.get(URL).json()["local"] is True
    assert http.put(URL, json=change).json()["results"] == [SAMPLE]
    assert http.get(URL).json()["revision"] == 1
    assert (tmp_path / "requirement-audit.sqlite3").exists()


def test_local_release_sync_preview_merge_and_conflict(client, tmp_path):
    import json

    from scripts.sync_requirement_audit import sync

    before = client.put(URL, json=dict(revision=0, catalog=CATALOG, results=[SAMPLE])).json()
    addition = dict(CATALOG["requirements"][0], id="A03", title="new")
    delta = dict(release="R9.1", requirements=[addition],
                 results=[dict(SAMPLE, id="A03", target="R9.1 · isolated")])
    sync(tmp_path, delta)
    assert client.get(URL).json() == before
    with pytest.raises(ValueError):
        sync(tmp_path, delta, 0)
    sync(tmp_path, delta, 1)
    current = client.get(URL).json()
    assert current["results"] == [SAMPLE, *delta["results"]]
    assert len(current["catalog"]["requirements"]) == 3
    backup = json.loads((tmp_path / "audit-history/before-v2.json").read_text("utf8"))
    assert backup["catalog"] == before["catalog"] and backup["results"] == [SAMPLE]
    with pytest.raises(ValueError):
        sync(tmp_path, dict(release="R10", results=delta["results"]), 2)
    assert client.get(URL).json() == current
