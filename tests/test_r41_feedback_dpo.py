"""R41 聊天反馈：赞/踩落盘、API、导出与手机同步投影契约测试。"""

from __future__ import annotations

import importlib.util
import json
import sqlite3
import sys
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.admin.api import get_context
from app.admin.feedback_api import router as feedback_router
from app.memory.db import Database
from app.memory.feedback import FeedbackStore, ensure_r41_feedback_schema
from clients.sync.replica import project_mobile_snapshot

ROOT = Path(__file__).resolve().parents[1]


def _add_message(
    db: Database,
    *,
    role: str,
    content: str,
    meta: dict[str, Any] | None = None,
    world: str = "default",
    conversation: str = "private:1",
) -> int:
    cursor = db.execute(
        "INSERT INTO messages(world_id,conversation_id,role,content,iso,epoch,meta_json)"
        " VALUES(?,?,?,?,?,?,?)",
        (
            world,
            conversation,
            role,
            content,
            "2026-12-16T12:00:00",
            1.0,
            json.dumps(meta or {}, ensure_ascii=False),
        ),
    )
    return int(cursor.lastrowid or 0)


@pytest.fixture
def app_context(tmp_path: Path) -> Iterator[SimpleNamespace]:
    db = Database(tmp_path / "mutsumi.db")
    context = SimpleNamespace(
        memory=SimpleNamespace(db=db, world_id="default"),
        settings=SimpleNamespace(data_dir=tmp_path, admin_token=""),
    )
    try:
        yield context
    finally:
        db.close()


@pytest.fixture
def client(app_context: SimpleNamespace) -> Iterator[TestClient]:
    app = FastAPI()
    app.include_router(feedback_router)
    app.dependency_overrides[get_context] = lambda: app_context
    with TestClient(app) as test_client:
        yield test_client


def test_schema_idempotent_and_mobile_projection_drops_feedback(app_context: SimpleNamespace) -> None:
    db: Database = app_context.memory.db
    ensure_r41_feedback_schema(db)
    ensure_r41_feedback_schema(db)
    columns = {str(row["name"]) for row in db.query("PRAGMA table_info(persona_feedback)")}
    assert {
        "id",
        "world_id",
        "conversation_id",
        "message_id",
        "message_key",
        "rating",
        "defect_tags_json",
        "ideal_rewrite",
        "note",
        "scene",
        "context_json",
        "user_text",
        "assistant_text",
        "created_at",
        "updated_at",
    } <= columns
    indexes = {str(row["name"]) for row in db.query("PRAGMA index_list(persona_feedback)")}
    assert "idx_persona_feedback_world" in indexes

    db.execute("DROP TABLE persona_feedback")
    ensure_r41_feedback_schema(db)
    assert db.scalar("SELECT count(*) FROM sqlite_master WHERE name='persona_feedback'") == 1

    db.execute(
        "INSERT INTO persona_feedback(world_id,message_key,rating,created_at,updated_at)"
        " VALUES('default','ev:1','up',1,1)"
    )
    with closing(sqlite3.connect(":memory:")) as snapshot:
        db._conn.backup(snapshot)  # noqa: SLF001 - 测试同步投影使用同一连接
        project_mobile_snapshot(snapshot)
        assert (
            snapshot.execute(
                "SELECT name FROM sqlite_master WHERE name='persona_feedback'"
            ).fetchone()
            is None
        )
        assert (
            snapshot.execute(
                "SELECT count(*) FROM sqlite_master"
                " WHERE type='index' AND name='idx_persona_feedback_world'"
            ).fetchone()[0]
            == 0
        )
        assert snapshot.execute("SELECT count(*) FROM messages").fetchone()[0] == 0


def test_feedback_crud_autofill_and_idempotent_upsert(
    client: TestClient, app_context: SimpleNamespace
) -> None:
    db: Database = app_context.memory.db
    _add_message(db, role="user", content="今天有点累", meta={"scene": "together"})
    _add_message(db, role="assistant", content="那就早点休息。", meta={"scene": "together"})
    _add_message(db, role="user", content="晚饭吃了拉面", meta={"scene": "remote"})
    assistant_id = _add_message(
        db, role="assistant", content="热汤面挺好。", meta={"scene": "remote"}
    )

    response = client.post(
        "/api/memory/feedback",
        json={
            "message_key": f"msg:{assistant_id}",
            "message_id": assistant_id,
            "rating": "down",
            "defect_tags": ["over_talk", "turning_word"],
            "ideal_rewrite": "嗯，吃面吧。",
            "note": "太啰嗦",
        },
    )
    assert response.status_code == 200
    payload = response.json()
    assert payload["ok"] is True
    item = payload["item"]
    assert item["message_id"] == assistant_id
    assert item["conversation_id"] == "private:1"
    assert item["rating"] == "down"
    assert item["user_text"] == "晚饭吃了拉面"
    assert item["assistant_text"] == "热汤面挺好。"
    assert item["scene"] == "remote"
    assert [entry["content"] for entry in item["context"]] == [
        "今天有点累",
        "那就早点休息。",
        "晚饭吃了拉面",
    ]
    assert item["context"][0]["scene"] == "together"
    assert item["defect_tags"] == ["over_talk", "turning_word"]
    assert item["ideal_rewrite"] == "嗯，吃面吧。"

    listing = client.get("/api/memory/feedback").json()
    assert listing["total"] == 1
    assert listing["up_count"] == 0
    assert listing["down_count"] == 1
    assert listing["with_rewrite_count"] == 1
    assert listing["counts"]["down_count"] == 1
    assert listing["items"][0]["message_key"] == f"msg:{assistant_id}"
    assert client.get("/api/memory/feedback?rating=up").json()["items"] == []
    assert client.get("/api/memory/feedback?rating=down").json()["items"][0]["rating"] == "down"

    updated = client.post(
        "/api/memory/feedback",
        json={"message_key": f"msg:{assistant_id}", "rating": "up"},
    ).json()["item"]
    assert updated["id"] == item["id"]
    assert updated["rating"] == "up"
    assert updated["defect_tags"] == []
    assert updated["ideal_rewrite"] == ""
    assert db.scalar("SELECT count(*) FROM persona_feedback") == 1
    assert client.get("/api/memory/feedback").json()["with_rewrite_count"] == 0

    deleted = client.delete(f"/api/memory/feedback/msg:{assistant_id}")
    assert deleted.status_code == 200
    assert client.get("/api/memory/feedback").json()["items"] == []
    assert client.delete(f"/api/memory/feedback/msg:{assistant_id}").status_code == 404


def test_event_id_resolution_and_validation(client: TestClient, app_context: SimpleNamespace) -> None:
    db: Database = app_context.memory.db
    user_id = _add_message(db, role="user", content="在吗", meta={"client_id": "evt-123"})
    assistant_id = _add_message(db, role="assistant", content="在。")

    assert client.post("/api/memory/feedback", json={"rating": "up"}).status_code == 422
    assert (
        client.post(
            "/api/memory/feedback", json={"message_key": "ev:x", "rating": "meh"}
        ).status_code
        == 422
    )

    response = client.post(
        "/api/memory/feedback",
        json={
            "message_key": "ev:evt-123",
            "event_id": "evt-123",
            "rating": "up",
            "assistant_text": "在。",
        },
    )
    assert response.status_code == 200
    item = response.json()["item"]
    assert item["message_id"] == assistant_id
    assert item["user_text"] == "在吗"
    assert item["conversation_id"] == "private:1"
    assert item["assistant_text"] == "在。"
    assert user_id != assistant_id


def test_delivery_event_id_resolution_fills_assistant_text(
    client: TestClient, app_context: SimpleNamespace
) -> None:
    db: Database = app_context.memory.db
    _add_message(db, role="user", content="这个鸡看着真不错", meta={"scene": "together"})
    assistant_id = _add_message(
        db,
        role="assistant",
        content="黄油那层才香。烤过油才润。",
        meta={"scene": "together", "event_id": "delivery-abc123"},
    )

    response = client.post(
        "/api/memory/feedback",
        json={
            "message_key": "ev:delivery-abc123",
            "rating": "down",
            "ideal_rewrite": "黄油那层香。烤过油的……好吃。",
        },
    )
    assert response.status_code == 200
    item = response.json()["item"]
    assert item["message_id"] == assistant_id
    assert item["conversation_id"] == "private:1"
    assert item["scene"] == "together"
    assert item["user_text"] == "这个鸡看着真不错"
    assert item["assistant_text"] == "黄油那层才香。烤过油才润。"


def test_export_endpoint_and_cli_import_feedback(
    client: TestClient, app_context: SimpleNamespace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sample_reply = "其实没关系，想说也行，随时告诉我"
    client.post(
        "/api/memory/feedback",
        json={
            "message_key": "msg:1",
            "rating": "up",
            "assistant_text": "好。",
            "user_text": "晚安",
            "scene": "remote",
        },
    )
    client.post(
        "/api/memory/feedback",
        json={
            "message_key": "msg:2",
            "rating": "down",
            "assistant_text": sample_reply,
            "user_text": "有点累",
            "scene": "together",
            "defect_tags": ["ai_counselor", "turning_word"],
            "ideal_rewrite": "累了就睡。",
            "note": "太像客服",
        },
    )
    client.post(
        "/api/memory/feedback",
        json={
            "message_key": "msg:3",
            "rating": "down",
            "assistant_text": "嗯嗯",
            "user_text": "嗯",
            "scene": "remote",
            "defect_tags": ["over_talk"],
        },
    )

    exported = client.post("/api/memory/feedback/export")
    assert exported.status_code == 200
    summary = exported.json()
    assert summary["ok"] is True
    assert summary["sft_chosen"] == 2
    assert summary["dpo_pairs"] == 1
    assert summary["path"].replace("\\", "/").endswith("eval_datasets/feedback_dpo.jsonl")

    out = tmp_path / "eval_datasets" / "feedback_dpo.jsonl"
    assert out.is_file()
    lines = [json.loads(line) for line in out.read_text("utf-8").splitlines() if line.strip()]
    assert len(lines) == 2
    required = {
        "id",
        "split",
        "category",
        "scene",
        "context",
        "user",
        "chosen",
        "rejected",
    }
    assert all(required <= set(line) for line in lines)
    down = next(line for line in lines if line["rating"] == "down")
    assert down["chosen"]["bubbles"] == ["累了就睡。"]
    assert down["rejected"]["bubbles"] == [sample_reply]
    assert down["user"] == "有点累"
    assert down["scene"] == "together"
    assert down["rejected_type"] == "ai_counselor"
    assert set(down["defect_tags"]) == {"ai_counselor", "turning_word"}
    assert down["chosen"]["bubbles"][0] != down["rejected"]["bubbles"][0]
    up = next(line for line in lines if line["rating"] == "up")
    assert up["chosen"]["bubbles"] == ["好。"]
    assert up["user"] == "晚安"

    cli_db = tmp_path / "cli_mutsumi.db"
    db = Database(cli_db)
    try:
        store = FeedbackStore(db, "default")
        store.upsert(
            message_key="msg:10",
            rating="up",
            assistant_text="在。",
            user_text="在吗",
            scene="remote",
        )
        store.upsert(
            message_key="msg:11",
            rating="down",
            assistant_text="出戏台词",
            user_text="你好",
            scene="together",
            defect_tags=["ooc_sweet"],
            ideal_rewrite="嗯。",
        )
    finally:
        db.close()

    cli_out = tmp_path / "cli_feedback.jsonl"
    spec = importlib.util.spec_from_file_location(
        "eval_persona_dpo_r41", ROOT / "tools" / "eval_persona_dpo.py"
    )
    assert spec is not None and spec.loader is not None
    tool = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tool)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "eval_persona_dpo.py",
            "--import-feedback-db",
            str(cli_db),
            "--out",
            str(cli_out),
        ],
    )
    tool.main()
    cli_lines = [
        json.loads(line) for line in cli_out.read_text("utf-8").splitlines() if line.strip()
    ]
    assert len(cli_lines) == 2
    assert any(line["rejected"]["bubbles"] == ["出戏台词"] for line in cli_lines)
    assert not any(line["chosen"]["bubbles"] == ["出戏台词"] for line in cli_lines)
    assert any(line["chosen"]["bubbles"] == ["嗯。"] for line in cli_lines)


def test_feedback_requires_admin_token_when_configured(
    client: TestClient, app_context: SimpleNamespace
) -> None:
    app_context.settings.admin_token = "s3cret"
    assert client.get("/api/memory/feedback").status_code == 401
    ok = client.get("/api/memory/feedback", headers={"X-Admin-Token": "s3cret"})
    assert ok.status_code == 200
    created = client.post(
        "/api/memory/feedback",
        json={"message_key": "ev:auth", "rating": "up", "assistant_text": "嗯。"},
        headers={"Authorization": "Bearer s3cret"},
    )
    assert created.status_code == 200
