"""R53 event propagation. Isolated databases, no dispatch or model access."""
from datetime import timedelta
from types import SimpleNamespace

import pytest
import test_phase3_director_autonomy
from fastapi import HTTPException
from test_phase3_director_autonomy import DAY

from app.admin import desk_api
from app.companion import affairs, desk, initiative, runtime, state
from app.life.plan_lifecycle import reminder_is_pending
from app.life.plans import add_plan, update_plan
from app.memory import compiler
from app.proactive.contact import expression_stamp

rig = test_phase3_director_autonomy.rig


def record(stack, text):
    return stack.db.execute(
        "INSERT INTO messages(world_id,conversation_id,role,content,epoch,iso) VALUES(?,?,'user',?,?,?)",
        (stack.world_id, "friend", text, DAY.timestamp()-5, DAY.isoformat())).lastrowid


def create(s, title="答辩", hours=4, kind="todo", repeat="once"):
    return desk.apply(s, "friend", desk.Entry(action="add", title=title, kind=kind, repeat=repeat,
                      at=(DAY+timedelta(hours=hours)).isoformat()), DAY, manual=True)


def by_id(s, key):
    return next(r for r in desk.entries(s) if r["id"] == key)


def connect(ctx, uid, kind):
    s = ctx.memory
    item = by_id(s, uid)
    p = next(p for p in desk_api.overview(ctx)["proposals"][uid] if p["kind"] == kind)
    body = desk_api.Link(id=uid, revision=item["revision"], kind=kind, target=p["id"], version=p["version"])
    assert desk_api.link_entry(ctx, body)["ok"]
    with pytest.raises(HTTPException):
        desk_api.link_entry(ctx, body)


@pytest.mark.parametrize("end", ["plan", "todo", "cancel"])
def test_link_once_and_settle(rig, end):
    s = rig.memory
    uid = create(s)["id"]
    old = create(s, hours=3, kind="reminder")
    unrelated = create(s, hours=2, kind="alarm")
    repeat = create(s, hours=5, kind="reminder", repeat="daily")
    pid = add_plan(s.db, s.world_id, "参加答辩", now=DAY)
    assert not by_id(s, uid).get("links")
    connect(rig, uid, "plan")
    connect(rig, uid, "reminder")
    stamp = expression_stamp(s, "friend")
    moved = desk.apply(s, "friend", desk.Entry(action="edit", id=uid, revision=3, title="答辩",
                      at=(DAY+timedelta(hours=6)).isoformat()), DAY, manual=True)
    assert stamp != expression_stamp(s, "friend")
    new = by_id(s, old["id"])
    assert not reminder_is_pending(s.db, old["reminder"])
    assert new["at"] == (DAY+timedelta(hours=5)).isoformat()
    assert reminder_is_pending(s.db, new["reminder"])
    # Coalesce identical text and time into one delivery, without sharing cancellation.
    assert new["reminder"] == repeat["reminder"]
    with pytest.raises(ValueError, match="多项委托"):
        desk.cancel_reminder(s, "friend", new["reminder"], DAY)
    if end == "plan":
        assert update_plan(s.db, pid, status="done", now=DAY)
    else:
        desk.apply(s, "friend", desk.Entry(action="done" if end=="todo" else "cancel",
                   id=uid, revision=moved["revision"]), DAY, manual=True)
    status = "cancelled" if end == "cancel" else "done"
    assert by_id(s, uid)["status"] == status
    assert s.db.scalar("SELECT status FROM plans WHERE id=?", (pid,)) == status
    assert by_id(s, new["id"])["status"] == "cancelled"
    assert by_id(s, repeat["id"])["status"] == "active"
    assert reminder_is_pending(s.db, repeat["reminder"])
    assert by_id(s, unrelated["id"]) == unrelated


def test_rollback_or_detach(rig):
    s = rig.memory
    uid = create(s)["id"]
    alarm = create(s, hours=1, kind="reminder")
    connect(rig, uid, "reminder")
    before = desk.entries(s)
    with pytest.raises(ValueError):
        desk.apply(s, "friend", desk.Entry(action="edit", id=uid, revision=2, title="答辩",
                   at=(DAY+timedelta(hours=2)).isoformat()), DAY, manual=True)
    assert desk.entries(s) == before and reminder_is_pending(s.db, alarm["reminder"])
    affairs.link(s, uid, 2, "reminder", alarm["reminder"], 1, True, DAY)
    desk.apply(s, "friend", desk.Entry(action="cancel", id=uid, revision=3), DAY, manual=True)
    assert reminder_is_pending(s.db, alarm["reminder"])


@pytest.mark.parametrize("text", ["别取消答辩", "我还没完成答辩", "如果答辩结束了", "答辩结束了吗？", "答辩不用问了"])
def test_ambiguous_update(rig, text):
    s = rig.memory
    row = create(s)
    action = "cancel" if "取消" in text or "不用问" in text else "done"
    with pytest.raises(ValueError):
        desk.apply(s, "friend", desk.Entry(id=row["id"], revision=1, action=action, quote=text),
                   DAY, text=text, source="1")
    assert by_id(s, row["id"]) == row


async def test_unspecified_closure_preserves_independent_cards(rig):
    s = rig.memory
    for text in ("明天考试很紧张", "面试让我有点担心", "明天要交作业"):
        record(s, text)
    await compiler.compile_card(s.db, s.world_id, now=DAY)
    view = compiler.director_view(s.db, s.world_id, DAY)
    assert len(view["latent_concerns"]) == 2 and view["open_loops"]
    compiler.settle_user_turn(s.db, s.world_id, "解决了", DAY)
    assert compiler.director_view(s.db, s.world_id, DAY) == view
    compiler.settle_user_turn(s.db, s.world_id, "考试结束了，考完了", DAY)
    after = compiler.director_view(s.db, s.world_id, DAY)
    assert len(after["latent_concerns"]) == 1 and after["open_loops"] == view["open_loops"]


@pytest.mark.parametrize("early", [True, False])
async def test_source_retired_before_or_after_compilation(rig, early):
    s = rig.memory
    q = "明天考试有点紧张"
    mid = record(s, q)
    item = desk.apply(s, "friend", desk.Entry(action="add", title="考试", quote=q), DAY,
                      text=q, source="inbox:external")
    affairs.bind_message(s.db, s.world_id, "friend", "external", mid, q)
    if not early:
        await compiler.compile_card(s.db, s.world_id, now=DAY)
        assert compiler.contact_material(s.db, s.world_id, DAY)
    desk.apply(s, "friend", desk.Entry(action="done", id=item["id"], revision=1, quote="考完了"),
               DAY, text="考完了", source="inbox:end")
    await compiler.compile_card(s.db, s.world_id, now=DAY, mode="nightly")
    assert not compiler.contact_material(s.db, s.world_id, DAY)
    assert s.db.scalar("SELECT content FROM messages WHERE id=?", (mid,)) == q


async def test_legacy_reminder_and_followup(rig):
    s = rig.memory
    q = "明天下午提醒我去答辩"
    opts = dict(stack=s, conversation="friend", source="inbox:abc", source_text=q, now=DAY)
    at = (DAY+timedelta(days=1)).isoformat()
    result = await runtime.execute("remember_reminder", dict(quote=q, text="答辩", at=at), **opts)
    assert by_id(s, result["daybook_id"])["reminder"] == result["id"]
    f = await runtime.execute("remember_followup", dict(quote=q, reason="答辩进展", at=at), **opts)
    assert not desk.cancel_reminder(s, "wrong", result["id"], DAY)
    assert desk.cancel_reminder(s, "friend", result["id"], DAY)
    assert not desk.cancel_reminder(s, "friend", result["id"], DAY)
    assert by_id(s, result["daybook_id"])["status"] == "cancelled"
    assert s.db.scalar("SELECT status FROM contact_followups WHERE id=?", (f["id"],)) == "closed"


@pytest.mark.parametrize("mode", ["dismiss", "expired", "answered", "invalid"])
def test_interrupted_question(rig, mode):
    s = rig.memory
    text = "你当时在想什么呢？"
    mid = record(s, text)
    for _ in range(2):
        affairs.interrupted(s, "friend", mid, text if mode != "invalid" else "替我设置闹钟吗？", text, DAY)
    waiting = affairs.pending_questions(s, DAY)
    if mode == "invalid":
        assert not waiting
        return
    assert len(waiting) == 1 and not initiative.intentions(s, DAY, 2)
    later = DAY + timedelta(minutes=12)
    state.advance(s.db, later, world_id=s.world_id)
    assert len(initiative.intentions(s, later, 2)) == 1
    key = waiting[0]["id"]
    if mode == "dismiss":
        assert desk_api.dismiss(SimpleNamespace(memory=s), key)["ok"]
    elif mode == "answered":
        state.finish_ready(s, later, [key])
    else:
        state.advance(s.db, DAY+timedelta(hours=12), world_id=s.world_id)
    assert not affairs.pending_questions(s, later)
