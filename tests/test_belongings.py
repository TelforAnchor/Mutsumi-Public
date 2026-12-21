from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as NS

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.admin.api import get_context
from app.admin.desk_api import router
from app.life import belongings as b

T = datetime(2026, 12, 21, 10, tzinfo=timezone(timedelta(hours=8)))


@pytest.fixture
def room(db):
    role = NS(
        scene=dict(
            presence="together",
            scene="together",
            co_location="客厅",
            binding={"active": True, "started_at": T.isoformat()},
        ),
        phase={},
        key="morning",
        character=NS(location="客厅"),
        now=T,
    )
    return NS(
        db=db,
        world_id="test",
        role_snapshot=lambda now: role,
        settings=NS(life_objects_enabled=True, admin_token=""),
    )


def say(stack, text, *, name="蓝杯", spot="桌上", state="放置", n=1, at=T, raw=None):
    role = stack.role_snapshot(at)
    offered = b.relevant(stack, role, text, at)
    old = next((x for x in offered if x["name"] == name), {})
    change = dict(
        id=old.get("id", 0), revision=old.get("revision", 0), name=name, spot=spot, state=state, quote=text
    )
    b.accept(stack, role, at, [change], offered, f"m{n}", raw or text, at)


def test_identity_history_and_scope(room):
    say(room, "蓝杯放在桌上了")
    say(room, "蓝杯放在桌上了")
    (row,) = b.view(room, T)["items"]
    assert row["access"] == "眼前"
    say(room, "我把蓝杯放在厨房了", spot="厨房", n=2, at=T + timedelta(seconds=2))
    role = room.role_snapshot(T)
    now = T + timedelta(seconds=3)
    current, old = b.relevant(room, role, "蓝杯之前放在哪", now)
    assert current["id"] == old["id"] and current["spot"] == "厨房"
    assert old["spot"] == "桌上" and old["access"] == "历史位置"
    assert not b.guard(room, role, "拿起蓝杯", now, "main")
    assert not b.relevant(room, role, "今天天气好吗", now)


@pytest.mark.parametrize(
    "line",
    [
        "如果把蓝杯放在桌上",
        "我明天把蓝杯放在桌上",
        "蓝杯放在桌上了吗？",
        "我没放在桌上，蓝杯还在手里",
        "昨天我把蓝杯放在桌上",
    ],
)
def test_no_guess(room, line):
    say(room, line)
    assert not list(b.recent(room))


def test_remote_photo_and_stale_evidence(room):
    role = room.role_snapshot(T)
    role.scene.update(scene="remote", presence="remote", co_location="")
    say(room, "蓝杯放在桌上", raw="看这张照片")
    assert not list(b.recent(room))
    say(room, "我把蓝杯放在桌上了")
    assert b.view(room, T)["items"][0]["access"] == "用户一侧"
    assert not b.guard(room, role, "拿起蓝杯", T, "remote")
    assert b.guard(room, role, "抬头看向窗外", T, "remote")


def test_actor_leave_and_travel(room):
    role = room.role_snapshot(T)
    b.after_reply(room, role, "把谱子摊在桌上", T, "reply:1")
    say(room, "你带上了外套", name="外套", spot="", state="随身")
    assert b.guard(room, role, "翻开谱子", T, "main")
    role.scene["co_location"] = "酒店"
    role.phase["journey"] = 2
    assert not b.guard(room, role, "翻开谱子", T, "main")
    assert b.guard(room, role, "穿上外套", T, "main")
    assert not b.guard(room, role, "穿上外套", T + timedelta(hours=2), "main")


@pytest.mark.parametrize(
    ("state", "text"),
    [("归还", "我把蓝杯还给他了"), ("拿走", "小明拿走了蓝杯"), ("用尽", "蓝杯里的水喝完了")],
)
def test_closed(room, state, text):
    name = "蓝杯里的水" if state == "用尽" else "蓝杯"
    say(room, name + "放在桌上了", name=name)
    say(room, text, name=name, state=state, spot="", n=2)
    assert b.view(room, T)["items"][0]["access"] == state
    assert not b.guard(room, room.role_snapshot(T), "拿起" + name, T, "main")


def test_console_versions_and_ambiguous_identity(room):
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_context] = lambda: NS(
        memory=room, clock=NS(now=lambda: T), settings=room.settings
    )
    api = TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 12345))
    path = "/api/desk/objects"
    form = dict(name="蓝杯", spot="桌上")
    row = api.post(path, json=form).json()["items"][0]
    saved = dict(form, id=row["id"], revision=row["revision"], spot="窗边")
    assert api.post(path, json=saved).status_code == 200
    assert api.post(path, json=saved).status_code == 409
    assert api.post(path, json=form).status_code == 200
    say(room, "我把蓝杯放在门边了", spot="门边")
    assert len(api.get(path + "?history=true").json()["items"]) == 3
    assert len(api.get(path).json()["items"]) == 2
    room.settings.life_objects_enabled = False
    assert not b.relevant(room, room.role_snapshot(T), "蓝杯", T)
