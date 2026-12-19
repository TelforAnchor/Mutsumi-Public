# Offline R39 gates
import asyncio
import sys
from contextlib import closing
from datetime import datetime
from pathlib import Path
from time import perf_counter
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.companion.recollection import recollect
from app.companion.state import apply_residence_update
from app.llm.director import ResidenceProposal
from app.memory.db import Database
from app.memory.graph import rebuild_graph
from app.memory.hygiene import (
    apply_hygiene_batch,
    explicit_statement,
    factual,
    preview_hygiene,
    rollback_hygiene_batch,
)
from app.memory.migrate import ensure_r39_schema
from app.memory.profile import ProfileStore
from app.memory.retrieval import Retriever
from app.memory.stack import MemoryStack
from app.memory.state import StateStore
from app.memory.store import MemoryStore
from app.memory.temporal import epoch, resolve_current

NOW = datetime.fromisoformat("2026-12-15T16:00:00+08:00")
WORLD = "r39"


def stack_for(db, world=WORLD):
    store = MemoryStore(db, world)
    profile = ProfileStore(db, world)
    retriever = Retriever(store, profile, StateStore(db, world))
    stack = SimpleNamespace(
        db=db, world_id=world, store=store, profile=profile, retriever=retriever, settings=SimpleNamespace()
    )
    stack.recall = MemoryStack.recall.__get__(stack)
    return stack


async def gates(db):
    s = stack_for(db)
    p = s.profile

    def claim(slot, text, category="stable"):
        return p.upsert_claim(
            category=category, slot_key=slot, text=text, evidence_quote=text, anchor_now=NOW
        )

    async def ask(query):
        return await recollect(s, query, now=NOW, conversation="offline")

    plan = claim("返程", "计划于2026-10-31返回", "recent")
    assert "返回" not in p.render_for_prompt() and not resolve_current(db, WORLD, now=NOW)
    print("01 expiry")
    assert "返回" in (await ask("10月31日我计划干嘛")).prompt()
    print("02 historical")
    old, _ = s.store.add_fact("旧地点")
    new, _ = s.store.add_fact("新地点")
    s.store.update_fact(old, superseded_by=new, retracted_at=epoch(NOW))
    assert [i.id for i in s.retriever._fact_pool({}, now=NOW)] == [new]

    def home(scope, text, quote):
        return apply_residence_update(
            s, ResidenceProposal(scope, text, quote), text=quote, source="offline", now=NOW
        )

    home("temporary", "暂住老家", "我回老家过年了")
    home("permanent", "我搬到市中心了", "我搬到市中心了")
    assert "市中心" in p.render_for_prompt() and not p.claims(category="recent")
    assert db.scalar("SELECT status FROM claims WHERE slot_key='当前住处'") == "superseded"
    print("03 corrections")
    for text in ("私下叫小华", "公开叫华同学"):
        claim("称呼", text)
        assert text in p.render_for_prompt()
    assert len(p.claims(category="stable")) == 3
    print("04 exceptions")
    for quote in ("回宿舍了", "回自己家了"):
        assert not home("permanent", "双方已经同住", quote)
    assert "同住" not in p.render_for_prompt()
    print("05 residence")

    def episode(day, text):
        return s.store.add_episode(
            day=day, time_of_day="", title=text, summary=text, tags=["古典音乐", "日常", "小睦"]
        )

    first = episode("2026-12-01", "肖斯塔科维奇的交响乐")
    episode("2026-09-10", "用HD600听《沃尔塔瓦河》")
    rebuild_graph(db, WORLD)
    result = await ask("肖斯塔科维奇")
    assert (
        result.anchor_ids == [first]
        and len(result.graph_links) == 1
        and "HD600" in result.prompt()
        and "沃尔塔瓦河" in result.prompt()
    ), result
    print("06 two-hop")
    assert "HD600" not in (await ask("今天听音乐了")).prompt()
    print("07 generic")
    for text in ("如果以后搬过去", "打算明年搬家", "没有搬家"):
        assert not factual(text, text) and not home("permanent", "已搬家", text)
    assert not explicit_statement({"explicit": "false"}, "我已经搬家", "我已经搬家")
    print("08 factual")
    assert not resolve_current(db, "other", now=NOW)
    other = stack_for(db, "other")
    assert not (await recollect(other, "肖斯塔科维奇", now=NOW, conversation="offline")).entries
    print("09 isolation")
    extra = claim("约会", "计划于2026-10-30出发", "recent")
    batch = preview_hygiene(db, WORLD, NOW)
    assert apply_hygiene_batch(db, WORLD, batch["batch_id"], now=NOW)["applied"] == 2
    p.edit_claim(plan.claim_id, text="人工修改")
    report = rollback_hygiene_batch(db, WORLD, batch["batch_id"], now=NOW)
    assert (
        report["skipped"] == 1
        and p.get_claim(plan.claim_id).text == "人工修改"
        and p.get_claim(extra.claim_id).status == "confirmed"
    )
    print("10 rollback")


async def benchmark(db):
    stack = stack_for(db, "bench")
    rng = np.random.default_rng(39)
    vectors = rng.normal(size=(4500, 256)).astype("float32")
    with db.write():
        db.execute_many(
            "INSERT INTO episodes(world_id,day,title,summary,created_at,embedding) VALUES('bench','2026-12-14','音乐会',?,?,?)",
            [(f"音乐会第{i}场", NOW.isoformat(), v.tobytes()) for i, v in enumerate(vectors[:1500])],
        )
        db.execute_many(
            "INSERT INTO facts(world_id,text,created_at,embedding) VALUES('bench',?,?,?)",
            [(f"古典音乐{i}", NOW.isoformat(), v.tobytes()) for i, v in enumerate(vectors[1500:])],
        )
        from app.memory.text import tokens

        for table, kind, column in (("facts", "fact", "text"), ("episodes", "episode", "summary")):
            rows = db.query(f"SELECT id,{column} FROM {table} WHERE world_id='bench'")
            db.execute_many(
                "INSERT INTO search_fts(tokens,kind,row_id) VALUES(?,?,?)",
                [(tokens(r[1]), kind, r[0]) for r in rows],
            )
    rebuild_graph(db, "bench")
    ensure_r39_schema(db)
    changes = db._conn.total_changes
    ensure_r39_schema(db)
    assert db._conn.total_changes == changes

    async def embed(texts):
        return [vectors[int(t.split()[-1])].tolist() for t in texts]

    stack.retriever.embedder = embed
    samples = []
    for i in range(40):
        start = perf_counter()
        result = await stack.retriever.retrieve(
            f"古典音乐会 {i}", relevant=True, include_profile=False, track_usage=False, now=NOW
        )
        samples.append(1000 * (perf_counter() - start))
        assert result.debug["semantic"] and result.episodes and result.facts
    p95 = float(np.percentile(samples, 95))
    print(f"11 migration and retrieval P95 {p95:.2f} ms")
    assert p95 <= 120


async def main():
    with closing(Database(Path(":memory:"))) as db, patch("time.time", return_value=NOW.timestamp()):
        await gates(db)
        await benchmark(db)
    print("11/11 PASS")


if __name__ == "__main__":
    asyncio.run(main())
