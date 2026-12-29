"""Only directly supported current preferences may inform an everyday choice."""
from datetime import datetime
from types import SimpleNamespace

import pytest

from app.companion.recollection import choice_memory, recollect, _recognize
from app.memory.preferences import stated
from test_recollection import memory, NOW, CONVERSATION
from test_r52_evidence_and_topics import add, worker, Models


def tea(profile, *, quote="我喜欢喝乌龙茶", text="他喜欢喝乌龙茶", slot="饮品偏好", **more):
    return profile.upsert_claim(category="stable", slot_key=slot, text=text, evidence_quote=quote,
                                anchor_now=NOW, **more).claim


@pytest.mark.parametrize("q", ["晚饭买点什么喝", "想喝点什么", "帮我挑杯喝的", "我平常喜欢喝什么"])
async def test_drink_implicit_use_without_episode(db, store, profile, state, q):
    stack = memory(db, store, profile, state)
    stack.profile = profile
    item = tea(profile)
    async def avoid(*args, **kwargs):
        pytest.fail("An unambiguous choice needs no event retrieval")
    stack.recall = avoid
    result = await recollect(stack, q, now=NOW, conversation=CONVERSATION)
    assert result.diagnostic()["claim_ids"] == [item.id]
    assert result.mode == "known" and not result.refs
    assert "乌龙茶" in result.prompt() and "因为" not in result.prompt()


@pytest.mark.parametrize("q", ["你想喝点什么", "给朋友买点什么喝", "昨天喝什么", "那次我们喝了什么",
                               "我为什么喜欢喝茶", "今天午饭吃了什么", "我今天不想喝茶，买点什么喝", "好啊"])
def test_distinct_questions(profile, q):
    tea(profile)
    assert not choice_memory(SimpleNamespace(profile=profile), q, NOW)


@pytest.mark.parametrize("kwargs", [
    dict(quote="朋友带了乌龙茶"), dict(quote="我今天喜欢喝乌龙茶"), dict(quote="比如，我喜欢喝乌龙茶"),
    dict(quote="我不喜欢喝乌龙茶"),dict(subject_key="other"),dict(context_key="holiday"),
    dict(quote="我给她买了乌龙茶"),dict(quote="我喜欢喝乌龙茶吗"),dict(quote="他说我喜欢喝乌龙茶"),
])
def test_do_not_upgrade_a_single_event(profile, kwargs):
    tea(profile, **kwargs)
    assert not choice_memory(SimpleNamespace(profile=profile),"买点什么喝",NOW)


def test_a_meal_question_need_not_be_a_choice_for_him(profile):
    tea(profile, quote="我喜欢吃面条", text="他喜欢吃面条", slot="食物偏好")
    stack = SimpleNamespace(profile=profile)
    assert not choice_memory(stack, "今天午饭吃什么", NOW)
    assert not choice_memory(stack, "你中午吃什么", NOW)
    assert choice_memory(stack, "我们中午一起吃什么", NOW)


def test_correction_and_retirement(profile, db):
    stack = SimpleNamespace(profile=profile)
    old = tea(profile)
    new = tea(profile, quote="我不喜欢喝乌龙茶", text="他不喜欢喝乌龙茶")
    assert not choice_memory(stack, "买点什么喝", NOW)
    db.execute("UPDATE claims SET status='superseded' WHERE id=?",(old.id,))
    result = choice_memory(stack, "买点什么喝", NOW)
    assert "不喜欢" in result.prompt() and result.diagnostic()["claim_ids"] == [new.id]
    db.execute("UPDATE claims SET expires_at=? WHERE id=?",(NOW.timestamp(),new.id))
    assert not choice_memory(stack, "买点什么喝", NOW)


def test_long_tail_and_scoped_evidence(profile, db):
    stack = SimpleNamespace(profile=profile)
    old = tea(profile)
    db.execute("UPDATE claims SET last_seen='2000-01-01' WHERE id=?", (old.id,))
    for i in range(161):
        tea(profile, text=f"他喜欢色号{i}", slot=f"色号{i}", quote=f"我喜欢色号{i}")
    assert old.id not in [c.id for c in profile.claims(status="confirmed", limit=160)]
    assert _recognize(stack, "乌龙茶", NOW).id == old.id
    assert choice_memory(stack, "买点什么喝", NOW).entries[0]["id"] == old.id


@pytest.mark.parametrize("quote,expected", [("我不吃香菜",True),("我不喜欢吃香菜",True),
    ("比如我不吃香菜",False),("我今天不吃香菜",False),("我不吃香菜吗",False),("我不吃香菜才怪",False)])
def test_narrow_negation(quote, expected):
    assert bool(stated(quote, "我不吃香菜" if not expected else quote, "他"+quote[1:] if expected else "他不吃香菜")) == expected


async def test_negative_preference_after_review(store, profile, state):
    msg = "我不吃香菜"
    add(store, msg)
    m = Models()
    m.payload = dict(episode=dict(summary="他提到了自己的饮食偏好。", importance=.9),
                     claims=[dict(text="他不吃香菜",category="stable",slotKey="饮食偏好",
                                  explicit=True,evidenceQuote=msg)])
    m.reply["supported"] = ["claim0"]
    m.final = dict(decision="match",supported=["claim0"])
    report = await worker(store, profile, state, m).consolidate_pending(force=True)
    assert report.ok and len(profile.claims(status="confirmed")) == 1
    assert "不吃香菜" in choice_memory(SimpleNamespace(profile=profile), "帮我点菜", datetime.now(NOW.tzinfo)).prompt()



async def test_original_quote_requires_live_message_in_same_conversation(db, store, profile, state):
    stack = memory(db, store, profile, state)
    stack.profile = profile
    mid = store.add_message(CONVERSATION, "user", "我喜欢喝乌龙茶")
    db.execute("UPDATE messages SET epoch=? WHERE id=?", (NOW.timestamp(), mid))
    tea(profile, message_id=mid)
    q = "我喜欢喝什么，原话怎么说的"
    async def check(conv):
        return await recollect(stack, q, now=NOW, conversation=conv, deliberate=True)
    result = await check(CONVERSATION)
    assert result.mode == "quoted" and result.diagnostic()["message_ids"] == [mid]
    assert (await check("private:2")).mode != "quoted"
    unrelated = await recollect(stack, "我喜欢喝汽水的原话", now=NOW, conversation=CONVERSATION, deliberate=True)
    assert unrelated.mode != "quoted"
    db.execute("UPDATE messages SET content='已撤回' WHERE id=?", (mid,))
    assert (await check(CONVERSATION)).mode != "quoted"
