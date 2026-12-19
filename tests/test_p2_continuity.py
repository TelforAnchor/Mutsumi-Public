import contextlib
import json
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import recall_limits, reply_bubble_limit
from app.llm.finalize import finalize_reply
from app.llm.output import CharacterReply
from scripts import desktop_displays as displays
from scripts.cloud_continuity import CloudOutbox
from scripts.cloud_gateway import create_gateway_app
from scripts.desktop_capture import LocalCapture


def test_dual_monitor(tmp_path, monkeypatch):
    first = dict(value="one", primary=True, active=False, label="一", box=(0, 0, 2560, 1600))
    second = dict(value="two", primary=False, active=True, label="二", box=(-2560, 100, 0, 1540))
    screens = [first, second]
    boxes = []
    monkeypatch.setattr(displays, "physical_pixels", contextlib.nullcontext)
    monkeypatch.setattr(displays, "enumerate_screens", lambda user: screens)
    monkeypatch.setattr("scripts.desktop_capture.desktop_unlocked", lambda: True)
    monkeypatch.setattr("app.screen.capture_jpeg", lambda box=None: boxes.append(box) or b"frame")
    path = tmp_path / "capture.json"
    edge = LocalCapture(path)
    edge.configure("target", "foreground")
    assert not edge.grants["screen"]
    edge.configure("screen", True)
    edge = LocalCapture(path)
    assert edge.status()["resolved"] == "二"
    edge.collect({"kind": "screen"})
    first["active"], second["active"] = True, False
    edge.collect({"kind": "game"})
    edge.configure("target", "two")
    edge.collect({"kind": "game"})
    screens.pop()
    with pytest.raises(ValueError, match="断开"):
        edge.collect({"kind": "game"})
    with pytest.raises(ValueError):
        edge.configure("target", "other")
    assert boxes == [second["box"], first["box"], second["box"]]
    assert set(edge.grants) == {"screen", "audio"}
    edge.configure("target", "foreground")
    def moved(box):
        first["active"] = False
        return b"moved"
    monkeypatch.setattr("app.screen.capture_jpeg", moved)
    with pytest.raises(ValueError):
        edge.collect({"kind": "screen"})


def test_effective_limits_and_reply():
    settings = SimpleNamespace(recall_budget_tokens=8000, recall_episode_limit=8, recall_fact_limit=9, max_bubbles=5)
    assert recall_limits(settings, relevant=True)["tokens"] == 8000
    assert recall_limits(settings, compact=True)["episodes"] == 2
    assert recall_limits(settings, proactive=True)["tokens"] == 2400
    settings.recall_episode_limit = 0
    assert recall_limits(settings, compact=True)["episodes"] == 0
    settings.recall_budget_tokens = 300
    assert recall_limits(settings, proactive=True)["tokens"] == 300
    bubbles = ["我知道了。", "放在这里。", "下雨了吗？", "窗帘动了。", "等一下。"]
    assert finalize_reply(CharacterReply(text="", bubbles=bubbles), [], limit=reply_bubble_limit(settings)).bubbles == bubbles


async def test_followup_does_not_bypass_limits(monkeypatch):
    from app.companion import recollection as rec

    async def collect(*args, **kwargs):
        assert kwargs["budget"] == 200
        return rec.Recollection("followup", anchor_ids=[1, 2, 3],
            entries=[dict(kind="episode", date="2026-12-10", id=i, text="八" * length)
                     for i, length in [(1, 1500), (2, 15), (3, 28)]])
    monkeypatch.setattr(rec, "_collect", collect)
    stack = SimpleNamespace(settings=SimpleNamespace(recall_budget_tokens=200, recall_episode_limit=1))
    found = await rec.recollect(stack, "然后呢", now=None, conversation="fake")
    assert found.anchor_ids == [2] and found.refs == [{"kind": "episode", "id": 2}]


def runtime_for(tmp_path, handler):
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return SimpleNamespace(settings=SimpleNamespace(onebot_reverse_path="/ws/onebot"),
                          admin_token="test", upstream="http://example.invalid",
                          outbox=CloudOutbox(tmp_path, "fake", "test"), http=client, bulk_http=client)


def text(scene="remote"):
    return dict(id=str(uuid4()), scene=scene, text="隔离测试", at=1780000000)


async def test_gateway_degraded(tmp_path):
    def lost(request):
        raise httpx.ConnectError("unreachable")

    runtime = runtime_for(tmp_path, lost)
    client = TestClient(create_gateway_app(runtime), client=("127.0.0.1", 4321), base_url="http://127.0.0.1")
    assert client.get("/health").json()["cloudOffline"]
    assert "打开伴侣留言" in client.get("/").text
    assert "localPending" in client.get("/companion").text
    assert client.get("/api/status").status_code == 503
    assert client.post("/api/clients/input", json=text(), headers={"Origin":"https://other.invalid"}).status_code == 403
    assert client.post("/api/clients/input", json=text()).json()["queuedLocal"]
    assert client.post("/api/clients/input", json=dict(text(), picture="fake")).status_code == 503
    status = client.get("/api/desktop/continuity").json()
    assert status["pending"] == 1 and "隔离测试" not in str(status)
    await runtime.http.aclose()


async def test_restart_and_loss_of_ack(tmp_path):
    from fastapi import HTTPException
    info = dict(mode="cloud_brain", running=True, app=True, owner="pc", phase="sync")
    accepted = {}
    attempts = []
    def cloud(request):
        if request.method == "GET":
            return httpx.Response(200, json=info)
        item = json.loads(request.content)
        attempts.append(item["id"])
        assert accepted.setdefault(item["id"], item) == item
        if len(attempts) == 1:
            raise httpx.ReadTimeout("ack lost")
        return httpx.Response(200, json={"ok": True})

    runtime = runtime_for(tmp_path, cloud)
    first, second = text("together"), text()
    assert (await runtime.outbox.submit(runtime, first))["queuedLocal"]
    assert (await runtime.outbox.submit(runtime, first))["pending"] == 1
    with pytest.raises(HTTPException):
        await runtime.outbox.submit(runtime, dict(first, text="changed"))
    assert (await runtime.outbox.submit(runtime, second))["pending"] == 2
    assert CloudOutbox(tmp_path, "another", "test").status()["pending"] == 0
    queue = CloudOutbox(tmp_path, "fake", "test")
    await queue.flush(runtime)
    info.update(phase="ready", app=False)
    await queue.flush(runtime)
    assert attempts == [first["id"]]
    info.update(app=True)
    await queue.flush(runtime)
    assert queue.status()["pending"] == 0
    assert list(accepted.values()) == [first, second]
    assert attempts == [first["id"], first["id"], second["id"]]
    await runtime.http.aclose()


def test_bound_window_crops_and_stops_on_switch(tmp_path, monkeypatch):
    screen = dict(value="two", primary=False, active=True, label="二", box=(-2560, 100, 0, 1540))
    monkeypatch.setattr(displays, "physical_pixels", contextlib.nullcontext)
    monkeypatch.setattr(displays, "enumerate_screens", lambda user: [screen])
    monkeypatch.setattr("scripts.desktop_capture.desktop_unlocked", lambda: True)
    focus = ["window:game", (-2900, 300, -300, 1600)]
    monkeypatch.setattr(displays, "window_region", lambda user: focus)
    boxes = []
    monkeypatch.setattr("app.screen.capture_jpeg", lambda box: boxes.append(box) or b"frame")
    edge = LocalCapture(tmp_path / "capture.json")
    edge.configure("target", "pin")
    assert edge.target == focus[0] and not edge.grants["screen"]
    edge.configure("screen", True)
    edge.collect({"kind": "game"})
    focus[1] = (-2000, 100, -100, 1200)
    edge.collect({"kind": "screen"})
    focus[0] = "window:other"
    with pytest.raises(ValueError, match="暂停"):
        edge.collect({"kind": "screen"})
    assert boxes == [(-2560, 300, -300, 1540), (-2000, 100, -100, 1200)]


def test_zero_remaining_budget_blocks_first_neighbour(monkeypatch):
    from app.memory import retrieval

    retriever = object.__new__(retrieval.Retriever)
    retriever.settings = SimpleNamespace(memory_chain_enabled=True, read_width_coefficient=1, max_inject_packets=6)
    monkeypatch.setattr(retriever, "_neighbour_rows", lambda ids: [{"id": 2}])
    monkeypatch.setattr(retrieval, "_episode_item", lambda row: SimpleNamespace(estimated_tokens=lambda: 50))
    original = [SimpleNamespace(id=1)]
    assert retriever._expand_chain(original, budget=0)[0] == original
