"""An invitation must not silently erase either person's existing plans."""
import json
from datetime import timedelta

import pytest
import test_phase2_state_chain as chain
from test_appointments import change
from test_r38_dual_pass_and_timeline import decision, manifest, setup_models

from app.companion import desk, promises
from app.life import appointments as ap, interests
from app.llm import director

rig = chain.rig
NOW = chain.at(7, 20, 10)
CONV = "private:100"


def seed(rig):
    rig.time.now = NOW
    plan = dict(date=NOW.date().isoformat(), template_id="school_free",
                phases=[chain.phase("evening", "17:30", "24:00", "画水彩", location="家中", is_free=True)])
    rig.stack.db.execute("UPDATE life_day_plans SET plan_json=? WHERE date=?", (json.dumps(plan), plan["date"]))
    assert interests.apply(rig.stack, NOW, dict(op="start", title="画水彩", why="底色未干", next="画树影"), manual=True)
    change(rig.stack, ap.Proposal(op="book", day=plan["date"], slots=[
        ap.Slot(start="20:20", end="21:00", activity="一起看直播", location="家中")
    ]), 42, NOW, "好，一起看直播。")


@pytest.mark.parametrize("enabled", [True, False])
async def test_director_booking_and_actor_choice(rig, enabled):
    seed(rig)
    setup_models(rig, priority="agreed", inclination="counter")
    rig.settings.dialog_choice_enabled = enabled
    before = ap.active(rig.stack.db, NOW)
    await chain.say(rig, "一起出去走半小时吗？")
    manifest(rig)
    frame = json.loads(rig.models.chat_director.await_args_list[0].args[0][-1]["content"])
    card = frame["working_card"]
    assert ("agreed" in card) == enabled
    if enabled:
        assert "还有 10 分钟" in card["time_to_next"]
        assert "group" not in card["agreed"][0]
    messages = rig.models.chat.await_args.args[1]
    assert "一起看直播" in str(messages)
    assert ("想守住原约" in messages[-1]["content"]) == enabled
    assert ("还有 10 分钟" in messages[-1]["content"]) == enabled
    assert before == ap.active(rig.stack.db, NOW)
    assert interests.snapshot(rig.stack)[0]["next"] == "画树影"


async def test_cancel_during_director_invalidates_choice(rig):
    seed(rig)
    setup_models(rig)

    async def cancel(*args, **kw):
        change(rig.stack, ap.Proposal(op="cancel", replace="42"), 43, NOW, "取消今晚的约定")
        return decision(priority="agreed", inclination="counter")

    rig.models.chat_director.side_effect = cancel
    await chain.say(rig, "现在出门吗？")
    manifest(rig)
    text = rig.models.chat.await_args.args[1][-1]["content"]
    assert "重新判断" in text and "想守住原约" not in text and "还有 10 分钟" not in text


def test_time_and_optional_priority():
    booking = [{"start":"2026-12-07T20:00"}, {"start":"2026-12-08T00:05"}]
    assert "还有 235 分钟" in ap.time_left(booking, NOW)
    assert "还有 8 分钟" in ap.time_left(booking, chain.at(7, 23, 57))
    assert ap.time_left(booking, chain.at(8, 0, 5)) == ""
    for bad in (None, "随便写", {}, []):
        plan = director.parse_plan(decision(priority=bad, inclination="counter").text)
        assert plan.priority == ""
        assert not director.choice_hint(plan, ongoing=True, booked=True, changed=False)
    plan = director.parse_plan(decision(priority="ongoing", inclination="keep").text)
    assert not director.choice_hint(plan, ongoing=False, booked=True, changed=False)


@pytest.mark.parametrize("words,minutes", [
    ("现在还不行……再等一会儿，接完这块。", 3), ("等我十分钟，我先把底色接上。", 10),
    ("你别等我五分钟，我马上来。", 0), ("她说等我五分钟，我再来。", 0),
    ("再等一会儿，我先走了。", 0), ("等我十分钟，你先去吧。", 0), ("再等一会儿，车就来了。", 0),
    ("我再等一会儿，写完这一段。", 0), ("等我一下，我先接完这块？", 0),
])
def test_wait_followup_and_limits(rig, words, minutes):
    row = promises.capture(rig.stack, CONV, words, NOW, "reply")
    assert bool(row) == bool(minutes)
    if not minutes:
        return
    assert not row["device"] and len(desk.entries(rig.stack)) == 1
    assert not promises.due(rig.stack, CONV, NOW+timedelta(minutes=2), include_future=True)["occurred"]
    assert promises.due(rig.stack, CONV, NOW+timedelta(minutes=minutes))["occurred"]
    assert not promises.due(rig.stack, "other", NOW+timedelta(minutes=minutes))


@pytest.mark.parametrize("line,fix", [
    ("（拿起手机）……二十点要看演出。散步改天可以吗？", True),
    ("十点二十要看直播，画还没干。", True),
    ("赶不上八点的直播了。", True),
    ("八点的直播？", False), ("八点的车票。", False),
    ("他说八点的直播。", False), ("不如八点看直播。", False),
    ("明天八点的直播。", False), ("八点半的直播。", False),
    ("八点有直播，九点有电影。", False), ("八点。", False),
])
def test_named_booking_guard(line, fix):
    from app.core.time_awareness import guard_booking
    from app.llm.output import parse_reply

    slots = [{"start":"2026-12-07T20:20","activity":"一起在家看只有一场的直播演出"}]
    reply = parse_reply(json.dumps({"reply_bubbles":[line],"emotion":"calm"}))
    before = str(reply)
    for at, rows, text in [(NOW, slots * 2, ""), (NOW, slots, "八点就走？"),
                           (NOW - timedelta(hours=2), slots, ""), (NOW + timedelta(minutes=11), slots, "")]:
        guard_booking(reply, at, rows, text)
        assert str(reply) == before
    guard_booking(reply, NOW, slots, "")
    assert ("appointment_time_corrected" in reply.warnings) == fix
    assert ("二十点二十分" in str(reply)) == fix


async def test_correct_before_delivery_and_memory(rig):
    seed(rig)
    setup_models(rig, priority="agreed", inclination="decline")
    rig.models.chat.side_effect = lambda *a, **k: chain.ChatResult(
        text=json.dumps({"reply_bubbles":["赶不上八点的直播了。"], "emotion":"calm"}))
    await chain.say(rig, "要不要一起去散步？")
    manifest(rig)
    delivered = rig.stack.db.scalar("SELECT content FROM messages WHERE role='assistant' ORDER BY id DESC LIMIT 1")
    assert "二十点二十分" in delivered


@pytest.mark.parametrize("question,quote,accepted", [
    ("那现在呢？", "现在", False), ("看完以后呢？", "他说好", False), ("那现在呢？", "", False),
    ("好，看完再走。", "好，看完再走", True),
])
async def test_counterproposal_needs_evidence_before_booking(rig, question, quote, accepted):
    seed(rig)
    setup_models(rig)
    ids = []
    for role, text in [("user", question), ("assistant", "直播看完再去散步。")]:
        mid = rig.stack.store.add_message(CONV, role, text, meta={"delivery_status":"confirmed"})
        rig.stack.db.execute("UPDATE messages SET iso=?,epoch=? WHERE id=?", (NOW.isoformat(), NOW.timestamp(), mid))
        ids.append(mid)
    proposal = ap.Proposal(op="book", day=NOW.date().isoformat(), user_agreement=quote,
                           slots=[ap.Slot(start="21:00", end="21:30", activity="一起散步", location="附近")])
    rig.models.chat_director.return_value = chain.ChatResult(text=proposal.model_dump_json())
    await ap.reconcile(rig.stack, rig.models, CONV, *ids, verify_timing=True)
    assert "user_agreement" in rig.models.chat_director.await_args.args[0][0]["content"]
    booked = ap.groups(ap.active(rig.stack.db, NOW))
    assert any(s["group"] == "42" for s in booked)
    assert any(s["activity"] == "一起散步" for s in booked) == accepted
