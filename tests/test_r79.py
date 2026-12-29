"""Exercise the desk, scheduler, role snapshots and delivery; never call a real channel."""
import json
from datetime import timedelta
from types import SimpleNamespace

import pytest
import test_contact_chain
import test_phase2_state_chain as chain
from test_contact_chain import NOW, decision
from app.companion import autonomy, desk, interaction, promises
from app.companion.moments import MomentsService
from app.proactive import contact

rig = test_contact_chain.rig
dialog = chain.rig
KEY = "private:1"


@pytest.mark.parametrize("words", ["等我五分钟。", "再等一小会。", "……稍后告诉你。", "我三分钟后回你。", "14:08我来找你。"])
def test_only_her_desk(rig, words):
    stack, *_ = rig
    row = promises.capture(stack, KEY, words, NOW, "first")
    assert row and row["kind"] == "thought" and not row["device"] and not row.get("reminder")
    assert not promises.due(stack, KEY, NOW)
    assert promises.due(stack, KEY, NOW + timedelta(minutes=8))
    assert promises.capture(stack, KEY, words, NOW + timedelta(minutes=1), "first") == row
    assert not desk.close_thought(stack, row["id"], NOW, "done")
    assert len(desk.entries(stack)) == 1


@pytest.mark.parametrize("words", ["不用等我一下", "可能查完告诉你", "你说等我五分钟", "等我一下？",
                                   "等一下", "等我吃完饭", "别等我五分钟", "我不想查完告诉你", "比如，等我一下"])
def test_not_a_promise(words):
    assert not promises.parse(words, NOW)


async def test_dialog_capture_only_after_ack(dialog):
    dialog.settings.day_assistant_enabled = True
    dialog.models.chat.return_value = chain.ChatResult(text='{"reply_bubbles":["等我五分钟。"],"emotion":"calm"}')
    def msg(i):
        return chain.IncomingMessage(i,100,200,"private","好了吗",[],[],"用户",
                                     int(dialog.time.now.timestamp()), companion_meta={"scene":"remote"})
    dialog.sender.send_text.return_value = dialog.sender.send_bubbles.return_value = False
    await dialog.pipeline.handle(msg(1))
    assert not desk.entries(dialog.stack)
    dialog.sender.send_text.return_value = dialog.sender.send_bubbles.return_value = True
    await dialog.pipeline.handle(msg(2))
    assert desk.entries(dialog.stack)[0]["promise"]["source"] == "inbox:2"


def context(rig):
    stack, models, planner, sender = rig
    settings = stack.settings
    settings.event_autonomy_enabled = True
    t = SimpleNamespace(key=KEY, world_id=stack.world_id)
    ctx = SimpleNamespace(settings=settings, models=models, proactive=planner, memory=stack, clock=planner.clock,
                          _stopping=False, gateway=SimpleNamespace(busy=False), _can_deliver=lambda:True,
                          access=SimpleNamespace(owner=lambda:t, proactive_targets=lambda:[t], proactive_quota=lambda _:6))
    ctx.moments = MomentsService(ctx)
    return ctx


async def test_offline_reading_contact_and_replay(rig):
    stack, models, planner, sender = rig
    ctx = context(rig)
    contact.initialize(stack, KEY, NOW, 0)
    row = promises.capture(stack, KEY, "我查完告诉你。", NOW, "inbox:3")
    assert not promises.due(stack, KEY, NOW)
    rid = stack.db.execute("INSERT INTO companion_readings(world_id,query,at,content) VALUES(?,?,?,?)",
                           (stack.world_id, "闭馆日", NOW.timestamp(), json.dumps({"original_text":"周一闭馆"}))).lastrowid
    promises.reading_finished(stack, row["id"], rid, NOW)
    ref = promises.due(stack, KEY, NOW)
    assert ref["evidence"] == "周一闭馆"
    ctx._can_deliver = lambda:False
    assert "等待" in await autonomy.check(ctx, lane="contact")
    assert not models.calls and not sender.sent
    ctx._can_deliver = lambda:True
    models.script = [json.dumps(dict(action="contact_full", form="remark", resume_id=row["id"], topic="闭馆日")),
                     decision(text="周一闭馆。", resolution="result")]
    assert await autonomy.check(ctx, lane="contact") == "contact_full"
    assert sender.sent == ["周一闭馆。"]
    assert desk.entries(stack)[0]["status"] == "done"
    assert not promises.due(stack, KEY, NOW + timedelta(days=1))
    assert not promises.valid(stack, ref, "new")
    assert "周一闭馆" in str(models.calls[1])


@pytest.mark.parametrize("status", ["unknown", "failed", "confirmed"])
async def test_delivery_fences(rig, status):
    stack, models, planner, sender = rig
    row = promises.capture(stack, KEY, "再等一小会。", NOW-timedelta(minutes=4), "first")
    frame = interaction.context(stack, stack.role_snapshot(NOW), KEY, NOW, stack.settings, {})
    frame["commitment"] = promises.due(stack, KEY, NOW)
    plan = interaction.intention(frame, {"form":"remark","resume_id":row["id"]})
    sender.delivery_status = status
    models.script = [decision(resolution="result")]
    result = await contact.run(planner, stack, KEY, send=True, force=True, effort="full", interaction=plan)
    assert sender.sent, result.blocked_reason
    assert bool(promises.due(stack, KEY, NOW + timedelta(minutes=30))) == (status == "failed")
    assert (desk.entries(stack)[0]["status"] == "done") == (status == "confirmed")


async def test_no_reading_receipt_no_fake_result(rig):
    stack, models, planner, sender = rig
    row = promises.capture(stack, KEY, "查完告诉你。", NOW-timedelta(minutes=20), "first")
    frame = interaction.context(stack, stack.role_snapshot(NOW), KEY, NOW, stack.settings, {})
    frame["commitment"] = promises.due(stack, KEY, NOW)
    plan = interaction.intention(frame, {"form":"remark","resume_id":row["id"]})
    models.script = [decision(text="查到了。", resolution="result")]
    result = await contact.run(planner, stack, KEY, send=True, force=True, effort="full", interaction=plan)
    assert not sender.sent and "依据" in result.blocked_reason
    desk.apply(stack, KEY, desk.Entry(action="cancel", id=row["id"]), NOW, manual=True)
    assert not promises.due(stack, KEY, NOW)



@pytest.mark.parametrize("events", [True, False])
async def test_timer_honoured_without_another_message(rig, events):
    stack, models, planner, sender = rig
    ctx = context(rig)
    ctx.settings.event_autonomy_enabled = events
    row = promises.capture(stack, KEY, "等我五分钟。", NOW - timedelta(minutes=5), "first")
    models.script = [json.dumps(dict(action="contact_full", form="remark", resume_id=row["id"], topic="整理琴谱")),
                     decision(text="整理好了。", resolution="result")]
    assert await autonomy.check(ctx, lane="contact" if events else "combined") == "contact_full"
    assert desk.entries(stack)[0]["status"] == "done"
    assert sender.sent == ["整理好了。"]


async def test_user_clarifies_before_timer(dialog):
    stack = dialog.stack
    row = promises.capture(stack, "private:100", "等我五分钟。", dialog.time.now, "first")
    words = "抱歉，没找到那本书。"
    dialog.models.chat.return_value = chain.ChatResult(text=json.dumps({"reply_bubbles":[words],"emotion":"calm",
        "promise":{"id":row["id"],"words":words,"resolution":"explain"}}, ensure_ascii=False))
    msg = chain.IncomingMessage(31,100,200,"private","找到了吗",[],[],"用户",
                                int(dialog.time.now.timestamp()),companion_meta={"scene":"remote"})
    await dialog.pipeline.handle(msg)
    assert desk.entries(stack)[0]["status"] == "done"


def test_edit_supersedes_and_never_creates_alarm(rig):
    stack, *_ = rig
    row = promises.capture(stack, KEY, "等我一下。", NOW-timedelta(minutes=8), "first")
    ref = promises.due(stack, KEY, NOW)
    edit = desk.Entry(action="edit", id=row["id"], revision=row["revision"], kind="alarm", owner="her",
                      title=row["title"], at=(NOW+timedelta(minutes=15)).isoformat())
    with pytest.raises(ValueError):
        desk.apply(stack, KEY, edit, NOW, manual=True)
    desk.apply(stack, KEY, edit.model_copy(update={"kind":"thought"}), NOW, manual=True)
    assert not promises.valid(stack, ref, "old") and not promises.due(stack, KEY, NOW)
    assert promises.due(stack, KEY, NOW+timedelta(minutes=15))
    assert not desk.entries(stack)[0]["device"]


async def test_defer_and_later_cancel_during_generation(rig):
    stack, models, planner, sender = rig
    ctx = context(rig)
    row = promises.capture(stack, KEY, "等我一下。", NOW-timedelta(minutes=4), "first")
    models.script = [json.dumps(dict(action="defer", next_minutes=7, reason="暂未找到"))]
    assert await autonomy.check(ctx, lane="contact") == "defer"
    assert not promises.due(stack, KEY, NOW)
    assert desk.entries(stack)[0]["status"] == "active"
    planner.clock.now = lambda:NOW+timedelta(minutes=8)
    models.script = [json.dumps(dict(action="contact_full", form="remark", resume_id=row["id"], topic="书"))]
    models.on_call = lambda:desk.apply(stack, KEY, desk.Entry(action="cancel", id=row["id"]), planner.clock.now(), manual=True)
    await autonomy.check(ctx, lane="contact")
    assert not sender.sent and desk.entries(stack)[0]["status"] == "cancelled"


def test_one_bound_reading_and_existing_thought(rig):
    stack, *_ = rig
    thought = desk.apply(stack, KEY, desk.Entry(action="add", owner="her", kind="thought",
                         title="博物馆闭馆时间", quote="博物馆"), NOW, text="查查博物馆什么时候闭馆")
    receipts = [{"ok":True, "thought_id":thought["id"]}]
    row = promises.capture(stack, KEY, "查完告诉你。", NOW, "first", receipts)
    assert len(desk.entries(stack)) == 1 and row["id"] == thought["id"]
    assert not promises.due(stack, KEY, NOW)
    assert not promises.due(stack, "private:99", NOW + timedelta(hours=1))


def test_crash_does_not_replay_pending_after_restart(rig):
    stack, *_ = rig
    promises.capture(stack, KEY, "等我一下。", NOW-timedelta(minutes=5), "first")
    ref = promises.due(stack, KEY, NOW)
    with stack.db.write():
        promises.reserve(stack, ref, "inflight")
    assert not promises.due(stack, KEY, NOW+timedelta(days=1))
    assert not promises.valid(stack, ref, "other")
    assert desk.entries(stack)[0]["promise"]["sending"] == "inflight"


def test_matched_events_keep_separate_triggers(dialog):
    stack = dialog.stack
    from app.companion import state
    state.update(stack, {"shared_home":True}, source="test", now=dialog.time.now)
    promises.capture(stack, KEY, "等你回来再告诉你。", dialog.time.now, "first")
    assert not promises.due(stack, KEY, dialog.time.now)
    dialog.time.now += timedelta(seconds=10)
    state.user_evidence(stack, stack.role_snapshot(), text="我到家了", conversation=KEY, source="inbox:2")
    assert promises.due(stack, KEY, dialog.time.now)["occurred"]
    assert not promises.due(stack, "private:2", dialog.time.now)


def test_actor_proposal_requires_delivered_words(rig):
    stack, *_ = rig
    proposal = {"words":"晚点我再给你发", "minutes":8}
    assert not promises.capture(stack, KEY, "嗯。", NOW, "x", proposal=proposal)
    row = promises.capture(stack, KEY, "晚点我再给你发。", NOW, "y", proposal=proposal)
    assert row["at"] == (NOW+timedelta(minutes=8)).isoformat()
    assert not promises.due(stack, KEY, NOW+timedelta(minutes=7))


def test_feature_switch(rig):
    stack, *_ = rig
    promises.capture(stack, KEY, "等我五分钟。", NOW-timedelta(minutes=6), "first")
    stack.settings.day_assistant_enabled = False
    assert not promises.due(stack, KEY, NOW)
    assert not promises.capture(stack, KEY, "等我一下。", NOW, "second")
    stack.settings.day_assistant_enabled = True
    assert promises.due(stack, KEY, NOW)
