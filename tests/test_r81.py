"""Personal questions are not instructions, and preferences do not belong to the other person."""
from datetime import timedelta

import pytest
import test_phase2_state_chain as chain
import test_phase3_director_autonomy as life
from test_r38_dual_pass_and_timeline import CONV, setup_models, manifest

from app.companion import interaction
from app.life import interests

dialog = chain.rig
rig = life.rig
Q = dict(quote="收集旧车票", text="想知道他为什么开始收集旧车票", when="下次他自己聊起旅行")


async def test_director_keeps_a_question_without_creating_a_fact(dialog):
    s, now = dialog.stack, dialog.time.now
    setup_models(dialog, personal_question=Q)
    await chain.say(dialog, "我会收集旧车票")
    manifest(dialog)
    item = interaction.personal(s, CONV, now)
    assert item["cue"] == Q["quote"]
    assert not interaction.personal(s, "private:2", now)
    assert interaction.personal(s, CONV, now+timedelta(days=1)) == item
    assert not interaction.personal(s, CONV, now+timedelta(days=4))
    assert not s.profile.claims()
    setup_models(dialog, inclination="keep")
    await chain.say(dialog, "别再问这个了", message_id=2)
    assert not interaction.personal(s, CONV, now)


def test_only_keep_questions_anchored_in_the_conversation(dialog):
    s, now = dialog.stack, dialog.time.now
    for words, proposal in [
        ("我在收拾东西", Q),
        ("比如我会收集旧车票", Q),
        ("想收集旧车票", dict(Q, text="想知道他是不是在桌上放了一杯水")),
        ("我会收集旧车票", dict(Q, text="他肯定是想家了吧？")),
        ("我会收集旧车票", dict(Q, when="")),
    ]:
        interaction.remember_question(s, CONV, now, words, proposal)
        assert not interaction.personal(s, CONV, now)
    interaction.remember_question(s, CONV, now, "我会收集旧车票", Q, outgoing="为什么？")
    assert not interaction.personal(s, CONV, now)
    interaction.remember_question(s, CONV, now, "我会收集旧车票", Q)
    wish = interaction.personal(s, CONV, now)
    frame = {"question":wish, "allow_wish":True}
    assert interaction.retain(frame, dict(action="pass"), CONV, now) == wish
    assert interaction.retain(frame, dict(action="contact_full",form="remark"), CONV, now) == wish
    assert not interaction.retain(frame, dict(action="contact_full",form="ask",use_question=True), CONV, now)
    assert not interaction.retain(frame, dict(action="pass",release_question=True), CONV, now)


def test_view_requires_new_practice_evidence(rig):
    s, now = rig.memory, rig.time.now
    assert interests.apply(s, now, dict(op="start",title="纸船折法", view="无依据的成功"))
    assert not interests.snapshot(s)[0].get("view")
    now += timedelta(minutes=10)
    eid = life.add_event(rig, "practice_finished", "纸船折法还是没弄懂", now, outcome="unchanged")
    goals = interests.brief(s, [dict(id=eid,kind="practice_finished",at=now.isoformat(),note="纸船折法还是没弄懂")])
    action = dict(op="unchanged", evidence_id=eid,revision=goals[0]["revision"], view="我更喜欢先折最外面。")
    assert not interests.apply(s, now, dict(action,evidence_id=eid+30), offered=goals)
    assert interests.apply(s, now, action, offered=goals)
    assert not interests.apply(s, now, action, offered=goals)
    assert interests.snapshot(s)[0]["view_source"] == eid
    assert action["view"] in interests.relevant(s,"纸船折法")
    assert not interests.relevant(s,"窗台的画片")
    assert not s.profile.claims()


@pytest.mark.parametrize("inclination,cue", [("guess","不确定性"),("decline","想拒绝"),("counter","商量别的安排")])
async def test_inclination_reaches_actor_without_binding_the_schedule(dialog,inclination,cue):
    setup_models(dialog, inclination=inclination)
    await chain.say(dialog,"一起去吗")
    manifest(dialog)
    assert cue in str(dialog.models.chat.await_args)



async def test_drop_question_even_during_sleep_and_without_reply(dialog):
    stack, now = dialog.stack, dialog.time.now
    interaction.remember_question(stack, CONV, now, "我会收集旧车票", Q)
    interaction.remember_question(stack, CONV, now, "不要再猜", {}, received_at=now-timedelta(minutes=1))
    assert interaction.personal(stack, CONV, now)
    dialog.time.now = chain.at(8, 1, 10)
    await chain.say(dialog, "不要再猜这件事了。")
    assert not interaction.personal(stack, CONV, dialog.time.now)
    assert not dialog.models.chat.await_count


@pytest.mark.parametrize("prefix", ["比如", "举例来说，", "你猜", "假装", "我猜"])
def test_examples_and_guesses_are_not_profile_evidence(prefix):
    from app.memory.hygiene import factual
    assert not factual(prefix + "我收集旧车票", "我收集旧车票")
    assert factual(prefix + "我收集旧车票。我喜欢蓝色。", "我喜欢蓝色")


async def test_unsupported_guess_cannot_survive_review_and_reopen(db, store, profile, state):
    from app.memory.db import Database
    from test_r52_evidence_and_topics import Models, worker

    quote = "我收集旧车票"
    store.add_message("local", "user", "举例来说，" + quote)
    store.add_message("local", "assistant", "我猜是因为想家。")
    store.add_message("local", "user", "猜错了。换个话题。")
    store.add_message("local", "assistant", "嗯。")
    models = Models()
    claim = dict(text="他因为想家而收集旧车票", evidenceQuote=quote)
    models.payload = dict(episode=dict(summary="他说这是举例，并否认了猜想。"),
                          facts=[claim], claims=[dict(claim, category="stable", explicit=True, slotKey="兴趣")])
    models.reply["supported"] = ["claim0", "fact0"]
    models.final = dict(decision="match", supported=["claim0", "fact0"])
    report = await worker(store, profile, state, models).consolidate_pending(force=True)
    assert report.ok and report.messages_consumed == 4
    reopened = Database(db.path)
    try:
        assert reopened.scalar("SELECT COUNT(*) FROM messages") == 4
        for table in ("facts", "claims", "candidates"):
            assert not reopened.scalar("SELECT COUNT(*) FROM " + table)
    finally:
        reopened.close()
