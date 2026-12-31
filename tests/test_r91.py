"""R91 conversation evidence, not automatic forgiveness. No production traffic."""
import json
from datetime import timedelta
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from test_r38_dual_pass_and_timeline import CONV, chain, decision, rig, setup_models  # noqa: F401
from app.admin.memory_api import update_understanding, working_card
from app.companion import state
from app.llm import director
from app.llm.client import ChatResult
from app.memory import understanding as u

# ruff: noqa: F811
FIRST = "电影票我退掉了，今晚我想自己待着。"
DOUBT = "他是不是不想再和我一起看电影了？"
EXPLAIN = "昨天退电影票是因为我发烧了，我还是想和你一起看电影。"
OPEN = dict(op="wonder", question=DOUBT, quote=FIRST)


def pending(r):
    return u.pending(r.stack, CONV, r.time.now, EXPLAIN)


def records(r):
    return u.records(r.stack.db, r.stack.world_id, CONV)


def plan(**proposal):
    return director.parse_plan(decision(misunderstanding=proposal).text)


async def apply(r, p, text=FIRST, source="first", offered=None):
    return await u.settle(r.stack, p, pending(r) if offered is None else offered, CONV, r.time.now, text, source)


async def open_case(r):
    assert await apply(r, plan(**OPEN))
    return pending(r)[0]["id"]


def verify(ref, quote=EXPLAIN):
    return ChatResult(json.dumps(dict(checks=[dict(id=ref, resolved=True, quote=quote)]), ensure_ascii=False))


async def test_real_dialog_pipeline_across_days(rig):
    s = rig.stack
    setup_models(rig, misunderstanding=OPEN,
                 appraisal=dict(sub_mood="失落", intensity=.62, tension_delta=6, unresolved_concern=DOUBT))
    await chain.say(rig, FIRST)
    assert rig.models.chat.await_count == 1
    first = pending(rig)[0]
    assert not state.snapshot(s).get("unresolved_concern")
    assert not s.profile.claims()
    rig.time.now = chain.at(8, 10, 12)
    setup_models(rig, misunderstanding=dict(op="clarify", id=first["id"], quote=EXPLAIN),
                 appraisal=dict(sub_mood="委屈", intensity=.45))
    actor = ChatResult('{"reply_bubbles":["嗯，我知道了。"],"emotion":"calm"}')
    rig.models.chat.side_effect = [verify(first["id"]), actor]
    await chain.say(rig, EXPLAIN, message_id=2)
    assert not rig.pipeline.stats["errors"]
    facts = json.loads(rig.models.chat_director.await_args.args[0][1]["content"])
    assert facts["working_card"]["doubts"][0]["id"] == first["id"]
    assert not pending(rig)
    assert records(rig)[0]["explanation"] == EXPLAIN
    assert "已澄清的事" in rig.models.chat.await_args.args[1][0]["content"]
    assert s.state.get().sub_mood == "委屈"
    assert not s.profile.claims()
    assert not s.db.scalar("SELECT count(*) FROM life_events WHERE kind='relationship_doubt' AND shareable")
    rig.time.now += timedelta(days=5)
    assert EXPLAIN in u.correction(s.db, s.world_id, CONV, "上回退电影票的事")
    assert not u.correction(s.db, s.world_id, "private:other", FIRST)
    assert not u.correction(s.db, s.world_id, CONV, "屋里冷不冷")
    batch = s.store.unconsolidated_messages(limit=10)
    assert "批次外" in u.for_batch(s.store, batch)
    assert DOUBT not in u.for_batch(s.store, batch)
    assert s.db.scalar("SELECT count(*) FROM messages WHERE role='user' AND content=?", (FIRST,)) == 1


@pytest.mark.parametrize("case", ["silent", "hypothetical", "example", "quote", "replay", "insufficient",
                                   "off", "repeat", "invalid", "undefined", "private"])
async def test_no_unfounded_doubt(rig, case):
    p, text, source = plan(**OPEN), FIRST, "first"
    if case == "silent":
        text = ""
    if case == "hypothetical":
        p.scene.hypothetical = True
    if case == "example":
        text = "比如说，" + text
    if case == "quote":
        p.misunderstanding["quote"] = "今天下雨"
    if case == "replay":
        await open_case(rig)
        text = "那明天再去。"
        p.misunderstanding.update(question="是不是这个星期都不去了？", quote=text)
    if case == "insufficient":
        p.confidence = .2
    if case == "off":
        rig.settings.misunderstanding_enabled = False
    if case == "repeat":
        await open_case(rig)
        source = "another"
    if case == "invalid":
        p.misunderstanding["question"] = "他一定不喜欢她了"
    if case == "undefined":
        p = director.parse_plan(decision(misunderstanding=7).text)
    if case == "private":
        source = ""
    assert not await apply(rig, p, text, source)
    assert len(records(rig)) == int(case in ("repeat", "replay"))
    rig.models.chat.assert_not_awaited()


@pytest.mark.parametrize("case", ["wrong_id", "ambiguous", "apology", "other", "stale", "off", "invented", "timeout"])
async def test_only_scoped_confirmation_can_change_a_doubt(rig, case):
    ref = await open_case(rig)
    before = pending(rig)
    text = {"apology": "对不起", "other": "我刚说的退票是上周的演出。"}.get(case, EXPLAIN)
    proposal = plan(op="clarify", id=ref + int(case == "wrong_id"), quote=text)

    async def answer(*args, **kwargs):
        if case == "off":
            rig.settings.misunderstanding_enabled = False
        if case == "stale":
            assert u.toggle(rig.stack, ref, rig.time.now, restore=False)
        if case == "timeout":
            raise TimeoutError
        if case in ("other", "ambiguous"):
            return ChatResult('{"resolved":false}')
        return verify(ref, "发烧后来医院" if case == "invented" else text)

    rig.models.chat.side_effect = answer
    assert not await apply(rig, proposal, text, "second", before)
    assert not records(rig)[0]["explanation"]
    assert not u.correction(rig.stack.db, rig.stack.world_id, CONV, text)


async def test_web_hide_restore_and_revision(rig):
    ref = await open_case(rig)
    rig.models.chat.return_value = verify(ref)
    assert await apply(rig, plan(op="clarify", id=ref, quote=EXPLAIN), EXPLAIN, "second")
    api = SimpleNamespace(memory=rig.stack, clock=rig.clock)
    row = (await working_card(api))["understandings"][0]
    assert row["explanation"] == EXPLAIN
    assert await update_understanding(row["revision"], "dismiss", api)
    with pytest.raises(HTTPException) as err:
        await update_understanding(row["revision"], "restore", api)
    assert err.value.status_code == 409
    assert not u.correction(rig.stack.db, rig.stack.world_id, CONV, FIRST)
    assert await update_understanding(records(rig)[0]["revision"], "restore", api)
    assert EXPLAIN in u.correction(rig.stack.db, rig.stack.world_id, CONV, FIRST)


@pytest.mark.parametrize("also", [False, True])
async def test_two_related_doubts_need_individual_evidence(rig, also):
    first = await open_case(rig)
    text = "另外我不想排长队买电影票。"
    assert await apply(rig, plan(op="wonder", quote=text, question="他是不是不想去电影院排长队？"), text, "other")
    second = next(i["id"] for i in pending(rig) if i["id"] != first)
    assert second != first
    extra = "下次电影票我愿意排队买。"
    explanation = EXPLAIN + extra if also else EXPLAIN
    rig.models.chat.return_value = ChatResult(json.dumps({"checks": [
        dict(id=first, resolved=True, quote=EXPLAIN),
        dict(id=second, resolved=also, quote=extra), dict(id=10001, resolved=True, quote=EXPLAIN)]}))
    assert await apply(rig, plan(op="clarify", id=first, quote=EXPLAIN), explanation, "third")
    data = json.loads(rig.models.chat.await_args.args[1][1]["content"])
    assert {i["id"] for i in data["cases"]} == {first, second}
    assert [i["id"] for i in pending(rig)] == ([] if also else [second])
    assert next(i for i in records(rig) if i["id"] == second)["explanation"] == (extra if also else "")
