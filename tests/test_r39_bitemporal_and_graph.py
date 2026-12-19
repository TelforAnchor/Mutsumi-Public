import asyncio
import sqlite3
from contextlib import closing
from datetime import datetime
from unittest.mock import patch

import pytest
import test_admin_api
import test_contact_chain
from test_adaptation import _payload

from app.companion.state import apply_residence_update
from app.life.timeline import decision, decision_notes
from app.llm.director import ResidenceProposal
from app.memory.adaptation import AdaptationStore
from app.memory.graph import rebuild_graph, spread
from app.memory.habit_selection import choose
from app.memory.hygiene import apply_hygiene_batch, preview_hygiene, rollback_hygiene_batch
from app.memory.maintenance import MemoryMaintenance
from app.memory.migrate import ensure_r39_schema
from app.memory.temporal import epoch, infer_temporal_bounds, resolve_as_of, visible_for_prompt
from clients.sync.replica import manifest
from tools.eval_memory_r39 import NOW, gates, stack_for

rig = test_contact_chain.rig
client = test_admin_api.client
context = test_admin_api.context


async def test_offline_contracts(db):
    with patch("time.time", return_value=NOW.timestamp()):
        await gates(db)


def test_half_open():
    anchor = datetime.fromisoformat("2026-10-20T22:00:00+08:00")
    bounds = infer_temporal_bounds(
        "recent", "返程", "计划于2026-10-31返回", anchor_now=anchor, timezone="Asia/Shanghai"
    )
    end = epoch(datetime.fromisoformat("2026-11-01T00:00:00+08:00"))
    assert bounds["expires_at"] == end and bounds["event_at"] == end - 86400
    assert visible_for_prompt(bounds, end - 1) and not visible_for_prompt(bounds, end)
    assert visible_for_prompt(bounds, end, mode="historical")
    assert not visible_for_prompt(dict(valid_until=end), end)
    assert not visible_for_prompt(dict(valid_from=end), end - 1)


def test_versioned_fact(db, store):
    with patch("time.time", return_value=100):
        key, _ = store.add_fact("蓝色")
    with patch("time.time", return_value=200):
        store.update_fact(key, retracted_at=200, valid_until=200)
    with patch("time.time", return_value=300):
        assert store.add_fact("蓝色") == (key, False)
    assert db.scalar("SELECT revision FROM facts") == 3
    assert db.scalar("SELECT count(*) FROM memory_sources WHERE kind='fact'") == 2
    assert [bool(resolve_as_of(db, "default", valid_at=t, known_at=t)) for t in (150, 250, 350)] == [
        True,
        False,
        True,
    ]


def test_migration(db, store):
    store.add_episode(
        title="琴房", day="2026-12-01", time_of_day="", summary="听琴", event_elements={"people": ["小林"]}
    )
    store.add_fact("旧记录")
    db.execute("UPDATE facts SET recorded_at=NULL")
    ensure_r39_schema(db)
    assert "小林" in db.scalar("SELECT people_json FROM episodes")
    assert db.scalar("SELECT recorded_at FROM facts") and db.scalar("SELECT valid_from FROM facts") is None
    before = db._conn.total_changes
    ensure_r39_schema(db)
    assert before == db._conn.total_changes


def test_lossless(store, profile, state, db):
    store.add_message("private:1", "user", "原始证据")
    db.execute("UPDATE messages SET epoch=1,consolidated=1")
    with patch.object(store, "prune_messages", side_effect=AssertionError):
        assert not MemoryMaintenance(store, profile, state).run_daily().messages_pruned
    assert db.scalar("SELECT content FROM messages") == "原始证据"


def test_candidate_dedup(profile):
    for source in ("model_note", "distillation"):
        profile.add_candidate(
            category="recent", slot_key="同槽", text="喜欢练琴", message_id=1, source=source
        )
    assert profile.candidates()[0].reinforcement == 1


async def test_parallel_notes(rig):
    stack, models, _, _ = rig
    item = AdaptationStore(stack.db, stack.world_id).create_manual(_payload([]), activate=True)
    models.script = ['{"ids":[1]}']
    with decision(stack, test_contact_chain.NOW):
        notes = decision_notes(stack)
        await asyncio.gather(asyncio.sleep(0), choose(stack, "练琴", mode="回复", notes_target=notes))
        selected_habit_ids = [h["id"] for h in decision_notes(stack)["habits"]]
        assert selected_habit_ids == [item["id"]]


def test_atomic_residence(db):
    stack = stack_for(db)
    with patch("app.life.world_ledger.change_entry", side_effect=RuntimeError), pytest.raises(RuntimeError):
        apply_residence_update(
            stack,
            ResidenceProposal("permanent", "住在武汉", "搬到武汉了"),
            text="搬到武汉了",
            source="test",
            now=NOW,
        )
    assert not db.scalar("SELECT count(*) FROM claims")


def test_graph_limits(db, store):
    keys = [
        store.add_episode(
            title="巴赫",
            day="2026-10-03",
            time_of_day="",
            summary="练习",
            tags=["晚上", "小睦", "古典音乐", "用户"],
        )
        for _ in range(12)
    ]
    rebuild_graph(db, "default")
    count = db.scalar("SELECT count(*) FROM memory_edges")
    rebuild_graph(db, "default")
    assert db.scalar("SELECT count(*) FROM memory_edges") == count
    assert not db.scalar(
        "SELECT count(*) FROM memory_entities WHERE canonical_name IN ('用户','小睦','晚上')"
    )
    hits = spread(db, "default", [("episode", keys[0])], now=NOW, max_visited=5, entities_only=True)
    assert 0 < len(hits) <= 4 and all(len(h["path"]) == 3 for h in hits)


async def test_vector_cache(db):
    stack = stack_for(db)

    async def embed(_):
        return [[1.0, 0.0]]

    r = stack.retriever
    r.embedder = embed
    stack.store.add_fact("示例", embedding=[1.0, 0.0])
    with patch.object(stack.store, "pinned", side_effect=AssertionError):
        for i in range(2):
            result = await r.retrieve("示例", include_profile=False, track_usage=False)
            assert result.facts[0].components["semantic"] == 1
            if not i:
                block = r.vector_index.matrices[("facts", 2)][0]
            assert r.vector_index.matrices[("facts", 2)][0] is block
    db.bump_revision()
    await r.retrieve("示例")
    assert r.vector_index.matrices[("facts", 2)][0] is not block


def test_tier_history(db, profile):
    old = profile.upsert_claim(category="stable", slot_key="称呼", text="公开名字")
    profile.set_status(old.claim_id, "superseded")
    profile.upsert_claim(category="boundary", slot_key="界限", text="别这样")
    batch = preview_hygiene(db, "default", NOW)
    assert batch["counts"]["C"] == batch["counts"]["D"] == 1
    key = batch["batch_id"]
    with pytest.raises(ValueError):
        apply_hygiene_batch(db, "default", key, tiers=["C"])
    assert (
        apply_hygiene_batch(db, "default", key, tiers=["C"], item_ids=[i["id"] for i in batch["items"]])[
            "applied"
        ]
        == 1
    )
    rollback_hygiene_batch(db, "default", key)
    assert profile.get_claim(old.claim_id).status == "superseded"


def test_mobile(db, store, profile, tmp_path):
    store.add_fact("旧事实", expires_at=1)
    profile.upsert_claim(category="recent", slot_key="返程", text="计划于2020-01-01返回")
    data = tmp_path / "fixture"
    data.mkdir()
    db.backup_to(data / "mutsumi.db")
    chunks = tmp_path / "chunks"
    parts = manifest(data, chunks)["files"]["mutsumi.db"]["parts"]
    path = tmp_path / "mobile.db"
    path.write_bytes(b"".join((chunks / k).read_bytes() for k in parts))
    with closing(sqlite3.connect(path)) as conn:
        assert conn.execute("SELECT archived FROM facts").fetchone()[0] == 1
        assert conn.execute("SELECT status FROM claims").fetchone()[0] == "superseded"
        assert not conn.execute("SELECT name FROM sqlite_master WHERE name='memory_edges'").fetchone()
    with closing(sqlite3.connect(data / "mutsumi.db")) as conn:
        assert conn.execute("SELECT archived FROM facts").fetchone()[0] == 0
        assert conn.execute("SELECT status FROM claims").fetchone()[0] == "confirmed"


def test_admin_routes(client, context):
    base = "/api/memory/audit-batches"
    batch = client.post(base + "/preview").json()
    url = base + "/" + batch["batch_id"]
    assert client.get(base).json()["items"]
    assert client.post(url + "/apply", json={"tiers": ["C"]}).status_code == 422
    assert client.post(url + "/apply", json={}).status_code == 200
    assert client.post(url + "/rollback").status_code == 200
    context.memory.store.add_fact("巴赫")
    assert client.get("/api/memory/graph/trace", params={"query": "巴赫"}).status_code == 200
    assert context.memory.db.scalar("SELECT hit_count FROM facts") == 0


def test_legacy_paging_and_optimistic_checks(db, profile):
    with db.write():
        db.execute_many(
            "INSERT INTO claims(world_id,claim_id,category,slot_key,text,status,first_seen,last_seen) VALUES('default',?,'stable','旧槽',?,?,'2026-10-01','2026-10-01')",
            [(str(i), str(i // 2), "superseded" if i < 1100 else "confirmed") for i in range(1288)],
        )
        db.execute(
            "INSERT INTO evidence(world_id,evidence_id,claim_id,evidence_quote,occurred_at) SELECT world_id,claim_id,claim_id,text,first_seen FROM claims"
        )
    batch = preview_hygiene(db, "default", NOW)
    assert batch["counts"] == {"A": 94, "B": 0, "C": 0, "D": 1100}
    profile.edit_claim("1287", text="保留行已修改")
    with pytest.raises(ValueError):
        apply_hygiene_batch(db, "default", batch["batch_id"], expected_hash="stale")
    result = apply_hygiene_batch(db, "default", batch["batch_id"])
    assert result["applied"] == 93 and result["skipped"] == 1
    assert rollback_hygiene_batch(db, "default", batch["batch_id"])["applied"] == 93
    assert db.scalar("SELECT count(*) FROM claims") == 1288
    assert db.scalar("SELECT count(*) FROM claims WHERE status='superseded'") == 1100


def test_single_scope_and_temporal_sources(db, profile, store):
    profile.upsert_claim(category="stable", slot_key="常住地", text="武汉", persona_scope="other")
    for n, slot in enumerate(("常住地", "长期居住地", "常住地")):
        db.execute(
            "INSERT INTO claims(world_id,claim_id,category,slot_key,text,status,first_seen,last_seen) VALUES('default',?,'stable',?,'旧','confirmed','','')",
            (str(n), slot),
        )
    profile.upsert_claim(category="stable", slot_key="长期居住地", text="北京")
    assert {c.text for c in profile.claims()} == {"武汉", "北京"}
    assert db.scalar("SELECT count(*) FROM claims WHERE status='superseded'") == 3
    event = store.add_episode(title="演奏", summary="巴赫", day="2026-10-12", time_of_day="")
    store.add_fact("当天演奏", source_episode_id=event)
    store.add_fact("第二天演奏", source_episode_id=event, event_at=epoch(datetime(2026, 10, 13)))
    r = stack_for(db, "default").retriever
    for day, label in ((12, "当天演奏"), (13, "第二天演奏")):
        date = datetime(2026, 10, day).date()
        assert [f.text for f in r._fact_pool({}, days=(date, date))] == [label]


def test_r39_audit_regression_fixes(db, store, profile):
    # 1. Version numbers like 6.3astra must not be misparsed as June 3rd before 2026-12-12
    anchor = datetime.fromisoformat("2026-12-12T18:00:00+08:00")
    bounds = infer_temporal_bounds(
        "recent",
        "近期忙碌事项",
        "玩家关注6.3astra，2026-12-12该版本发布后会忙一阵",
        anchor_now=anchor,
        timezone="Asia/Shanghai",
    )
    assert bounds["event_at"] == epoch(datetime.fromisoformat("2026-12-12T00:00:00+08:00"))
    assert bounds["expires_at"] == epoch(datetime.fromisoformat("2026-12-13T00:00:00+08:00"))

    # 2. Healthy evidence-backed sensitive/residence claims must NOT be put into Tier C supersede
    profile.upsert_claim(
        category="stable",
        slot_key="居住格局",
        text="若叶睦独居在自己的公寓；华在学校有宿舍",
        evidence_quote="她住公寓，我在学校有宿舍",
        evidence_kind="explicit",
        anchor_now=NOW,
    )
    profile.upsert_claim(
        category="relationship",
        slot_key="亲密程度",
        text="玩家会主动表达想念",
        evidence_quote="好想你",
        evidence_kind="explicit",
        anchor_now=NOW,
    )
    # Expired sensitive recent claim SHOULD still route to Tier C
    profile.upsert_claim(
        category="recent",
        slot_key="当前所在地",
        text="玩家在12月7日中午到达学校宿舍",
        evidence_quote="刚到宿舍",
        evidence_kind="explicit",
        anchor_now=datetime.fromisoformat("2026-12-07T12:00:00+08:00"),
    )
    batch = preview_hygiene(db, "default", NOW)
    assert batch["counts"]["C"] == 1
    assert any(i["tier"] == "C" and i["before"]["slot_key"] == "当前所在地" for i in batch["items"])
    assert not any(i["tier"] == "C" and i["before"]["slot_key"] in ("居住格局", "亲密程度") for i in batch["items"])

    # 3. Graph must ignore 来源:* / screen-watch hub tags and unify entity_type duplicates
    ep1 = store.add_episode(
        title="听乐",
        day="2026-10-01",
        time_of_day="",
        summary="今天听到了肖斯塔科维奇",
        tags=["来源:若叶睦", "屏幕印象", "msedge"],
    )
    ep2 = store.add_episode(
        title="旧事",
        day="2026-11-05",
        time_of_day="",
        summary="聊起旧交响曲",
        tags=["肖斯塔科维奇", "日常互动"],
    )
    rebuild_graph(db, "default")
    assert not db.scalar(
        "SELECT count(*) FROM memory_entities WHERE canonical_name IN ('来源:若叶睦','屏幕印象','msedge','日常互动')"
    )
    assert db.scalar("SELECT count(*) FROM memory_entities WHERE canonical_name='肖斯塔科维奇'") == 1
    linked_ids = {h["id"] for h in spread(db, "default", [("episode", ep1)], now=NOW, entities_only=True)}
    assert ep2 in linked_ids
