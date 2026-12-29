"""R52. No production settings, APIs or private samples are needed."""
import json
from datetime import time
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.admin.packets_api import ConfirmReview, confirm_review, packet_detail, recent_reviews
from app.core.clock import Clock
from app.llm.client import ChatResult
from app.memory.archive import verify_raw_archive
from app.memory.consolidate import Consolidator
from app.memory.summary_review import plan_topics


class Models:
    def __init__(self):
        self.settings = SimpleNamespace(summary_review_mode="auto", summary_review_model="reader",
                                        summary_review_topics=True, summary_review_expert="judge")
        self.reply = {"decision": "match"}
        self.final = None
        self.calls = []
        self.payload = {"episode": {"title": "约定", "summary": "他已经买了车票。"}}
        self.cut = 7
        self.fail = False

    def slot(self, _):
        return SimpleNamespace(model="writer")

    def is_available(self, _):
        return True

    async def chat(self, slot, messages, **kwargs):
        if self.fail:
            raise TimeoutError()
        self.calls.append(("writer", messages[-1]["content"]))
        return ChatResult(text=json.dumps(self.payload), model="writer")

    async def review_summary(self, messages, model):
        request = json.loads(messages[-1]["content"])
        self.calls.append((model, request))
        if isinstance(request, list):
            ids = [m["id"] for m in request]
            groups = [ids]
            if self.cut in ids and self.cut != ids[0]:
                groups = [ids[:ids.index(self.cut)], ids[ids.index(self.cut):]]
            answer = dict(segments=groups, splitAt=self.cut, evidence=[
                dict(id=m["id"], quote=m["text"], certain=True) for m in request if m["role"] == "user"])
        else:
            answer = (self.final or self.reply) if model == "judge" else self.reply
        return ChatResult(text=json.dumps(answer), model=model)


def worker(store, profile, state, models):
    async def embed(texts):
        return [[.1, .9] for _ in texts]
    return Consolidator(store=store, profile=profile, state=state, models=models,
                        clock=Clock("Asia/Shanghai", time(0, 30), time(7, 30)), embedder=embed)


def add(store, user):
    store.add_message("local", "user", user)
    store.add_message("local", "assistant", "我知道了。")


@pytest.mark.parametrize("case", ["normal", "stale", "pin", "edited", "disagreement"])
async def test_unverified_packet(store, profile, state, case):
    msg = "我打算周末买车票。"
    add(store, msg)
    m = Models()
    m.reply = dict(decision="uncertain")
    if case == "disagreement":
        m.final = dict(decision="match")
    m.payload.update(facts=[dict(text="已买票", evidenceQuote=msg)],
                     claims=[dict(text="已经买了车票", evidenceQuote=msg, explicit=True)])
    m.payload["episode"].update(unresolved=["乘车"], auto_pin=True, importance=.95, tags=["已买票"])
    w = worker(store, profile, state, m)
    stack = SimpleNamespace(world_id=store.world_id, db=store.db, store=store, consolidator=w)
    ctx = SimpleNamespace(memory=stack)
    report = await w.consolidate_pending(force=True)
    assert report.ok, report.error
    eid = report.episode_id
    row = await packet_detail(ctx, eid, "")
    assert row["review"]["held"] and row["review"]["before"] == m.payload["episode"]["summary"]
    assert msg in row["summary"] and "已经" not in row["summary"]
    assert not row["pinned"] and not row["unresolved"] and not row["tags"] and not row["thoughts"]
    assert not profile.claims() and not store.db.scalar("SELECT COUNT(*) FROM facts")
    body = ConfirmReview(title="出行意向", summary="他说打算周末买车票。", expectedTitle=row["title"],
                         expectedSummary=row["summary"])
    if case == "stale":
        body.expectedTitle = "旧版"
    elif case == "pin":
        store.db.execute("UPDATE episodes SET pinned=1 WHERE id=?", (eid,))
    elif case == "edited":
        store.update_episode(eid, summary="已经手动核对")
    else:
        assert (await confirm_review(ctx, eid, body))["embeddingReady"]
        assert (await recent_reviews(ctx, status="manual", offset=0))["items"][0]["id"] == eid
        assert store.get_episode(eid).summary == body.summary
    with pytest.raises(HTTPException) as problem:
        await confirm_review(ctx, eid, body)
    assert problem.value.status_code == 409
    assert verify_raw_archive(store.db.path.parent, row["rawArchiveRef"])[0]["content"] == msg


@pytest.mark.parametrize("bad", [None, 2, 3, 6, 11, 23, True, "7", "disabled", "correction"])
async def test_split_guards(store, bad):
    for i in range(6):
        add(store, f"这是第{i}次记录。")
    m = Models()
    if bad == "disabled":
        m.settings.summary_review_topics = False
    elif bad == "correction":
        add(store, "刚才我说错了。")
    else:
        m.cut = bad
    result = await plan_topics(m, store.unconsolidated_messages())
    assert not result or "cut" not in result


@pytest.mark.parametrize("retry", [True, False])
async def test_segment_recovery_and_coverage(store, profile, state, retry):
    for i in range(6):
        add(store, ("上课" if i < 3 else "出游") + str(i))
    m = Models()
    m.fail = retry
    first = await worker(store, profile, state, m).consolidate_pending(force=True)
    if retry:
        assert not first.ok
        m.fail = False
        first = await worker(store, profile, state, m).consolidate_pending(force=True)
    assert first.ok and first.messages_consumed == 6
    assert len(store.unconsolidated_messages()) == 6
    second = await worker(store, profile, state, m).consolidate_pending()
    assert second.ok and second.messages_consumed == 6 and first.episode_id != second.episode_id
    prompts = [text for name, text in m.calls if name == "writer"]
    assert len(prompts) == 2 and "出游" not in prompts[0] and "上课" not in prompts[1]
    assert not store.unconsolidated_messages()
    rows = store.db.query("SELECT * FROM consolidation_batches ORDER BY rowid")
    assert len(rows) == 2 and all(r["status"] == "complete" for r in rows)
    assert [i for row in rows for i in json.loads(row["source_ids"])] == list(range(1, 13))
    assert store.db.scalar("SELECT count(*) FROM archive_coverage") == 12


async def test_single_topic_reuses_blind_read(store, profile, state):
    for i in range(6):
        add(store, f"第{i}次记录。")
    m = Models()
    m.cut = None
    first = await worker(store, profile, state, m).consolidate_pending(force=True)
    assert first.ok and first.messages_consumed == 12
    assert [name for name, _ in m.calls] == ["reader", "writer", "reader"]


@pytest.mark.parametrize("agree", [True, False])
async def test_claim_requires_support(store, profile, state, agree):
    msg = "我平常喜欢喝红茶"
    add(store, msg)
    m = Models()
    m.payload = dict(episode=dict(summary="他喜欢喝红茶。", importance=.9),
                     facts=[dict(text="他每天喝茶", evidenceQuote=msg)],
                     claims=[dict(text="他喜欢喝红茶", category="stable", slotKey="饮料偏好",
                                  explicit=True, evidenceQuote=msg)])
    m.reply["supported"] = ["claim0", "fact0"]
    m.final = dict(decision="match", supported=["claim0"] if agree else [])
    w = worker(store, profile, state, m)
    vectors = []
    async def capture(texts):
        vectors.extend(texts)
    w.embedder = capture
    report = await w.consolidate_pending(force=True)
    assert report.ok and not report.facts_new and len(vectors) == 1
    assert len(profile.claims(status="confirmed")) == int(agree)


def test_weak_repetition_does_not_outvote_explicit(profile):
    f = dict(category="stable", slot_key="常住地")
    profile.upsert_claim(**f, text="他住在苏州", evidence_kind="explicit")
    for _ in range(3):
        profile.upsert_claim(**f, text="他住在杭州", evidence_kind="compression")
        profile.add_candidate(**f, text="他住在杭州")
    profile.promote_candidates()
    assert [r.text for r in profile.claims(status="confirmed")] == ["他住在苏州"]
    profile.upsert_claim(**f, text="他住在杭州", evidence_kind="explicit")
    assert [r.text for r in profile.claims(status="confirmed")] == ["他住在杭州"]


@pytest.mark.parametrize("clarification", [
    "我取消了车票。刚才这句话是他发过来的例句，我本人仍按原计划出发。",
    "下面是朋友的原话。\n我取消了车票。",
    "我取消了车票。更正，票还在手里。",
])
async def test_long_reported_correction_never_embeds_a_standalone_claim(store, profile, state, clarification):
    text = "甲" * 241 + "。" + clarification
    add(store, text)
    models = Models()
    models.reply = {"decision": "uncertain"}
    w = worker(store, profile, state, models)
    embedded = []

    async def capture(texts):
        embedded.extend(texts)
        return [[.1, .9] for _ in texts]

    w.embedder = capture
    report = await w.consolidate_pending(force=True)
    assert report.ok, report.error
    row = store.db.query_one("SELECT * FROM episodes WHERE id=?", (report.episode_id,))
    review = json.loads(store.db.scalar("SELECT detail FROM summary_reviews WHERE episode_id=?", (report.episode_id,)))
    assert review["held"] and review["coverage"]["incomplete"]
    assert "请查原始对话" in row["summary"] and "取消了车票" not in row["summary"]
    assert embedded and all("取消了车票" not in value for value in embedded)
    assert not profile.claims() and not store.db.scalar("SELECT count(*) FROM facts")
    assert verify_raw_archive(store.db.path.parent, row["raw_archive_ref"])[0]["content"] == text


def test_long_standalone_correction_records_exact_source_span():
    from app.memory.store import StoredMessage
    from app.memory.summary_review import evidence_only

    text = " " + "甲" * 245 + "。  取消晚餐，看展照旧。 "
    info = {"evidence": [{"id": 7}]}
    result = evidence_only([StoredMessage(7, "user", text, "", "", 0)], info)
    span, = info["coverage"]["fragments"]
    assert span["id"] == 7 and text[span["start"]:span["end"]] == "取消晚餐，看展照旧。"
    assert "节选" in result and "取消晚餐，看展照旧。" in result


@pytest.mark.parametrize("before", [True, False])
def test_long_excerpt_checks_neighboring_turn_even_if_not_selected(before):
    from app.memory.store import StoredMessage
    from app.memory.summary_review import evidence_only

    statement = "甲" * 245 + "。我取消了车票。"
    context = "这是他发来的例句。"
    texts = [context, "嗯。", statement] if before else [statement, "嗯。", context]
    batch = [StoredMessage(i, "assistant" if i == 2 else "user", text, "", "", 0)
             for i, text in enumerate(texts, 1)]
    info = {"evidence": [{"id": 3 if before else 1}]}
    result = evidence_only(batch, info)
    assert "请查原始对话" in result and "取消了车票" not in result
    assert info["coverage"]["incomplete"] and not info["coverage"]["fragments"]
