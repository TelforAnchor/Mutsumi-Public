"""R40 contract tests. Temp databases and in-process fakes only."""

import asyncio
import json
import sqlite3
from contextlib import closing
from datetime import timedelta
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from test_adaptation import _payload
from test_contact_chain import NOW, decision
from test_contact_chain import rig as contact_rig  # noqa: F401

from app.admin.api import require_admin
from app.admin.memory_api import router
from app.companion import state
from app.llm import director
from app.memory import compiler as c
from app.memory.adaptation import AdaptationStore
from app.memory.habit_selection import choose, habit_hints
from app.memory.migrate import ensure_r40_schema
from app.persona.expression import _AI_COUNSELOR
from app.proactive import contact
from clients.sync.replica import project_mobile_snapshot

T = int(NOW.timestamp())
W = "default"


def add(db, text="明天考试有点烦", t=T - 3600, role="user", world=W, meta=None):
    return db.execute(
        """INSERT INTO messages(world_id,conversation_id,role,content,epoch,iso,meta_json)
        VALUES(?,'private:1',?,?,?,?,?)""",
        (world, role, text, t, NOW.isoformat(), json.dumps(meta or {})),
    ).lastrowid


async def test_projection_and_upgrade(db):
    add(db)
    await c.compile_card(db, W, now=T)
    ensure_r40_schema(db)
    with closing(sqlite3.connect(":memory:")) as conn:
        db._conn.backup(conn)
        project_mobile_snapshot(conn)
        assert not conn.execute(
            "SELECT name FROM sqlite_master WHERE name IN ('latent_concerns','working_memory_cards')"
        ).fetchall()
        assert conn.execute("SELECT count(*) FROM messages").fetchone()[0] == 1
    assert db.scalar("SELECT count(*) FROM latent_concerns") == 1
    assert db.scalar("SELECT count(*) FROM working_memory_cards") == 1


async def test_grounding(contact_rig):  # noqa: F811
    stack, models, _, _ = contact_rig
    db = stack.db
    good = add(db, "回宿舍了")
    fake = add(db, "我真的很烦", role="assistant")
    add(db, "工作好烦", world="other")
    add(db, "要是考试很烦，我就回家")
    add(db, "我没说我考试很烦")
    add(db, "我最近有点烦吗？")
    add(db, "回避依恋")
    add(
        db,
        "（他通过聊天软件发来一条语音消息，转写：作业好烦）\n（声音印象：考试很烦）",
        meta={"raw_text": "[语音]"},
    )
    add(db, "照片\n图片里的人工作好烦", meta={"raw_text": "照片"})
    models.script = [
        json.dumps(
            {
                "concerns": [
                    {"source_message_ids": [fake], "quote": "我真的很烦"},
                    {"source_message_ids": [good], "quote": "回宿舍了", "observable_text": "同居"},
                    {"source_message_ids": [good], "quote": "回宿舍了", "topic": "心理防御"},
                    {"source_message_ids": [good], "quote": "宿舍"},
                    {"source_message_ids": [good], "quote": "躲着我"},
                ]
            }
        )
    ]
    await c.compile_card(db, W, now=T, models=models)
    view = c.review(db, W, T)
    assert len(view["concerns"]) == 1
    assert view["concerns"][0]["evidence_quotes"] == ["作业好烦"]
    card = view["current"]
    assert fake not in card["root_source_ids"]
    assert "我真的很烦" not in str(models.calls)
    assert len(card["rejected"]) >= 9
    assert "诊断词" in str(card["rejected"])
    for word in ("同居", "躲着我", "回避依恋", "心理防御", "工作好烦", "考试很烦"):
        assert word not in str(card["card"])
    assert not c.director_view(db, "other", T)


async def test_repeated_expiry_and_silent(db):
    add(db, t=T - c.DAY)
    await c.compile_card(db, W, now=T)
    first = c.review(db, W, T)["concerns"][0]
    assert first["expires_at"] == T + 2 * c.DAY
    add(db, "考试还是很烦", t=T)
    await c.compile_card(db, W, now=T)
    r = c.review(db, W, T)["concerns"][0]
    assert r["repeated"] and r["expires_at"] == T + 7 * c.DAY
    add(db, "考试怎么样", t=T + 24, role="assistant")
    await c.compile_card(db, W, now=T + 100, mode="nightly")
    assert r == {**c.review(db, W, T + 100)["concerns"][0], "remaining_seconds": 7 * c.DAY}
    actor = c.render_actor_card(db, W, T)
    assert (
        0 < len(actor) <= 200
        and len(actor.splitlines()) <= 3
        and "11月7日" in actor
        and "11月8日" in actor
        and "明天考试有点烦" in actor
    )
    end = T + 7 * c.DAY
    assert not c.render_actor_card(db, W, end)
    assert c.review(db, W, end)["concerns"][0]["status"] == "expired"


@pytest.mark.parametrize(
    "phrase",
    ["没事了", "解决了", "好多了", "考完了", "弄好了", "过去了", "别提了", "不想说", "不用问", "算了别管"],
)
async def test_settle_and_rollback(db, phrase):
    add(db)
    add(db, "明天考试")
    await c.compile_card(db, W, now=T)
    await c.compile_card(db, W, now=T + 1)
    c.settle_user_turn(db, W, phrase, T + 2)
    expected = "rejected" if c.REFUSE.search(phrase) else "resolved"
    assert c.review(db, W, T + 2)["concerns"][0]["status"] == expected
    assert not c.render_actor_card(db, W, T + 2)
    assert c.rollback(db, W, 1, T + 3)["version"] == 3
    assert not c.render_actor_card(db, W, T + 3)
    assert db.scalar("SELECT count(*) FROM messages") == 2


@pytest.mark.parametrize("freeze", [True, False])
async def test_race(contact_rig, freeze):  # noqa: F811
    stack, models, _, _ = contact_rig
    db = stack.db
    await c.compile_card(db, W, now=T)
    add(db)
    depths = []

    def change():
        depths.append(db._conn.in_transaction)
        if freeze:
            c.freeze(db, W, True, T)
        else:
            add(db, "来了")

    models.on_call = change
    models.script = ["{}"]
    result = await c.compile_card(db, W, now=T, models=models)
    assert depths == [False]
    assert result["status"] == ("frozen" if freeze else "yielded")
    assert db.scalar("SELECT count(*) FROM working_memory_cards") == 1
    assert not db.scalar("SELECT count(*) FROM latent_concerns")


async def test_dual_cadence(contact_rig):  # noqa: F811
    stack, models, _, _ = contact_rig
    add(stack.db, t=T - 1799)
    models.script = ["{}", "{}"]

    async def tick(now):
        return (await c.compile_stack(stack, now, scheduled=True))["status"]

    assert await tick(NOW) == "idle" and not models.calls
    assert await tick(NOW + timedelta(seconds=1)) == "active"
    assert await tick(NOW + timedelta(hours=1)) == "idle"
    sleep = NOW.replace(hour=stack.clock.live_sleep_start.hour, minute=stack.clock.live_sleep_start.minute)
    if sleep < NOW:
        sleep += timedelta(days=1)
    assert await tick(sleep + timedelta(minutes=29)) == "idle"
    assert await tick(sleep + timedelta(minutes=30)) == "active"
    assert await tick(sleep + timedelta(minutes=61)) == "idle"
    assert len(models.calls) == 2


async def test_exclusive(db):
    busy = []

    async def chat(*args, **kwargs):
        busy.append(1)
        peak.append(len(busy))
        await asyncio.sleep(0)
        busy.pop()
        return SimpleNamespace(text="{}")

    peak = []
    models = SimpleNamespace(chat=chat, is_available=lambda _: True)
    for w in ("a", "b"):
        add(db, world=w)
    await asyncio.gather(*(c.compile_card(db, w, now=T, models=models) for w in ("a", "b")))
    assert peak == [1, 1]


def test_admin_api(contact_rig):  # noqa: F811
    stack, models, _, _ = contact_rig
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[require_admin] = lambda: SimpleNamespace(memory=stack, clock=stack.clock)
    base = "/api/memory/working-card"
    add(stack.db)
    add(stack.db, "论文好烦")
    models.script = ["{}", "{}"]
    with TestClient(app) as api:
        assert api.post(base + "/compile", json={"mode": "bogus"}).status_code == 422
        assert api.post(base + "/compile", json={"mode": "incremental"}).json()["version"] == 1
        info = api.get(base).json()
        assert len(info["concerns"]) == 2 and info["history"][0]["version"] == 1
        assert api.post(base + "/freeze").json()["status"] == "frozen"
        assert not c.contact_material(stack.db, W, T)
        assert api.post(base + "/compile").json()["status"] == "frozen"
        assert api.post(base + "/unfreeze").json()["status"] == "active"
        assert api.post(base + "/compile", json={"mode": "nightly"}).json()["version"] == 2
        assert api.post(base + "/rollback/1").json()["version"] == 3
        assert api.post(base + "/rollback/77").status_code == 404
        for action, row in zip(["resolve", "reject"], info["concerns"], strict=True):
            url = f"/api/memory/concerns/{row['id']}/{action}"
            assert api.post(url + "?world=x").status_code == 404
            assert api.post(url).status_code == 200
        assert not c.render_actor_card(stack.db, W, T)


@pytest.mark.parametrize("sent,related", [(True, True), (False, True), (True, False)])
async def test_contact(contact_rig, sent, related):  # noqa: F811
    stack, models, planner, sender = contact_rig
    add(stack.db, t=T - c.DAY)
    await c.compile_card(stack.db, W, now=T)
    models.script = [decision(text="考试，怎么样了？" if related else "琴弦换好了。")]
    if not sent:
        sender.delivery_status = "failed"
    assert not (
        await contact.run(planner, stack, "private:1", send=True, source="window", force=True, daily_max=0)
    ).sent
    assert not models.calls
    result = await contact.run(
        planner, stack, "private:1", send=True, source="window", force=True, daily_max=2
    )
    assert "明天考试有点烦" in models.calls[-1][0]["content"]
    assert result.sent == sent
    row = c.review(stack.db, W, T)["concerns"][0]
    assert row["mention_count"] == int(sent and related)
    if sent and related:
        assert not c.mark_concern_mentioned(stack.db, W, row["id"], T + 2)
        assert not c.render_actor_card(stack.db, W, T + 2)


async def test_habits(contact_rig):  # noqa: F811
    stack, models, _, _ = contact_rig
    store = AdaptationStore(stack.db, W)
    a = store.create_manual({**_payload([]), "trigger": "聊到期末考试时"}, activate=True)
    await c.compile_card(stack.db, W, now=T)
    assert c.review(stack.db, W, T)["current"]["card"]["habit_hints"][0]["revision"] == a["revision"]
    diag = {}
    assert not await choose(stack, "小猫吃鱼", mode="回复", notes_target={}, diagnostics=diag)
    assert diag["habit_fast_path"] == "skip" and not models.calls
    models.script = ['{"ids":[1]}'] * 3
    for topic in ("考试", "复习"):
        assert await choose(stack, topic, mode="回复", notes_target={})
    b = store.create_manual({**_payload([]), "trigger": "聊到练琴时，除非我不在家"}, activate=True)
    hint = habit_hints([b])[0]
    assert hint["exceptions"] and hint["negatives"]
    await choose(stack, "小猫吃鱼", mode="回复", notes_target={})
    assert len(models.calls) == 3


def test_counselor(contact_rig):  # noqa: F811
    stack, _, _, _ = contact_rig
    for phrase in [
        "不回也没关系",
        "不用勉强自己",
        "随时都可以告诉我",
        "给你留点空间",
        "想说也行不想说也行",
        "我不催",
    ]:
        assert _AI_COUNSELOR.search(phrase)
        assert not c.clean(phrase)
    director.appraise(
        stack, director.AppraisalProposal(unresolved_concern="心理防御，轻声不催"), NOW, "private:1"
    )
    assert not state.snapshot(stack).get("unresolved_concern")
    role = stack.role_snapshot(NOW)
    role.scene["unresolved_concern"] = "别给他压力"
    assert "压力" not in director.snapshot(SimpleNamespace(avoid=[]), role, "private:1")
    assert "压力" not in c.safe_context(json.dumps(role.scene, ensure_ascii=False))


async def test_same_turn_resolution_and_48h(db):
    add(db, "考试有点烦。考完了。")
    add(db, "论文有点烦")
    await c.compile_card(db, W, now=T)
    rows = c.review(db, W, T)["concerns"]
    assert [(r["topic"], r["status"]) for r in rows] == [("论文", "active"), ("考试", "resolved")]
    db.execute("UPDATE latent_concerns SET last_mentioned_at=? WHERE status='active'", (T - 2 * c.DAY + 1,))
    assert c.contact_material(db, W, T) is None
    assert c.contact_material(db, W, T + 1)["quote"] == "论文有点烦"


async def test_snapshot_cannot_supply_roots(db):
    add(db, "明天准备画图")
    await c.compile_card(db, W, now=T)
    db.execute(
        "UPDATE working_memory_cards SET card_json=json_set(card_json,'$.open_loops[0].quote','明天准备同居')"
    )
    assert not c.render_actor_card(db, W, T)
    await c.compile_card(db, W, now=T + 1)
    assert not c.review(db, W, T + 1)["current"]["card"]["open_loops"]


async def test_rejection_survives_nightly_and_repeated_input(db):
    add(db)
    await c.compile_card(db, W, now=T)
    c.settle_user_turn(db, W, "不用问", T)
    add(db, "考试好烦", T + 10)
    await c.compile_card(db, W, now=T + 100, mode="nightly")
    assert not c.contact_material(db, W, T + 100)
    assert c.review(db, W, T + 100)["concerns"][0]["status"] == "rejected"


async def test_director_inputs_and_single_pass(contact_rig):  # noqa: F811
    from app.companion import runtime
    from app.llm.pipeline import Turn

    stack, models, _, _ = contact_rig
    add(stack.db)
    await c.compile_card(stack.db, W, now=T)
    state.update(stack, {"unresolved_concern": "别给他压力"}, source="test", now=NOW)
    view = c.director_view(stack.db, W, T)
    facts = director.objective(
        stack.role_snapshot(NOW),
        SimpleNamespace(entries=[], sections={}, recall={}),
        Turn("private:1", "最近"),
        "remote",
        "",
        None,
        working_card=view,
    )
    assert facts["working_card"]["latent_concerns"][0]["source_message_ids"] == [1]
    assert "别给他压力" not in str(facts["scene"])
    models.supports_tool_calls = True
    models.script = ['{"text":"嗯。"}']
    await runtime.chat(
        models, [{"role": "system", "content": "角色"}], stack=stack, conversation="private:1", now=NOW
    )
    assert "别给他压力" not in str(models.calls)


async def test_r40_audit_noise_filters(db):
    add(db, "晚了一点，普罗旺斯炖菜有点麻烦~", t=T - 3600)
    add(db, "先睡觉吧明天再看晚安", t=T - 3000)
    add(db, "这个柿子也挺好吃的", t=T - 2400)
    add(db, "今天有点累呢，晚上早点睡", t=T - 2000)
    add(db, "嗯，但我比较担心的是，周天应该还要开组会", t=T - 1800)
    await c.compile_card(db, W, now=T)
    info = c.review(db, W, T)
    assert len(info["concerns"]) == 1
    assert info["concerns"][0]["topic"] == "组会"
    assert "麻烦" not in str(info["concerns"])
    assert "柿子" not in str(info["current"]["card"])
    assert "晚安" not in str(info["current"]["card"]["open_loops"])
