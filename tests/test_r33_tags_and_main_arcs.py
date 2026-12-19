"""隔离验收二级人设、世界底账和用户主导的主线。"""

import json
from datetime import timedelta

import pytest
import test_contact_chain as contact
import test_phase3_director_autonomy as director
from fastapi import FastAPI
from fastapi.testclient import TestClient
from test_adaptation import _evidence, _payload

from app.admin.adaptation_api import router as adaptation_router
from app.admin.api import get_context, register_admin_routes
from app.life import main_arcs as arcs
from app.life.timeline import decision
from app.life.world_ledger import change_entry, ledger, relationship, render_world_ledger
from app.llm.context import daily_context
from app.memory.adaptation import AdaptationStore
from app.memory.habit_maintenance import apply, organize, undo
from app.memory.habit_selection import TURN_LIMIT, choose

rig = director.rig
contact_rig = contact.rig
NOW = director.DAY
ENTRY = dict(category="item", title="琴盒", detail="琴盒里有一枚银色徽章")


def habits(stack):
    return AdaptationStore(stack.db, stack.world_id)


def manual(store, text, **extra):
    return store.create_manual({**_payload([]), "behavior": text, **extra}, activate=True, now=NOW)


def test_legacy_26_items(db, tmp_path):
    store = AdaptationStore(db, "default")
    rows = [
        dict(
            _payload([]),
            id=str(i),
            origin="manual",
            updated_at=NOW.isoformat(),
            extra=i,
            status="active" if i < 22 else "revoked",
        )
        for i in range(26)
    ]
    old = json.dumps(dict(schema=1, version=30, frozen=False, items=rows, history=[]))
    db.set_meta(store.key, old)
    view = store.listing(tmp_path)
    assert db.get_meta(store.key) == old
    assert len(view["items"]) == 26 and sum(i["effective"] for i in view["items"]) == 22
    for i, row in enumerate(view["items"]):
        assert row["extra"] == i and row["tier"] == "habit" and row["weight"] == "normal"
        assert not row["locked"] and row["last_triggered_at"] == NOW.isoformat()
    store.act("2", "lock", data_dir=tmp_path)
    assert len(store.snapshot()["items"]) == 26


async def test_selection_priority_throttle_and_read_only(contact_rig):
    stack, models, _, _ = contact_rig
    store = habits(stack)
    for index in range(3):
        manual(store, f"阶段{index}", tier="milestone")
        manual(store, f"日常{index}")
    before = store.snapshot()
    assert TURN_LIMIT == 4
    for hours, read_only in ((12, True), (12, False), (13, False)):
        models.script = ['{"ids":[1,2,3]}']
        with decision(stack, NOW):
            prompt = await choose(
                stack, "练琴", mode="回复", now=NOW + timedelta(hours=hours), read_only=read_only
            )
            assert "【二级人设补丁 · 相处习惯与阶段印记】" in prompt
            assert prompt.index("阶段2") < prompt.index("日常0")
            assert prompt.count("\n- ") == 4 and "日常2" not in prompt and "阶段0" not in prompt
        if read_only:
            assert before == store.snapshot()
    assert (
        sum(
            i["last_triggered_at"] == (NOW + timedelta(hours=12)).isoformat()
            for i in store.snapshot()["items"]
        )
        == 4
    )


async def test_auto_apply_undo_evolution_lock_decay_and_recovery(rig, tmp_path):
    stack = rig.memory
    store = habits(stack)
    evidence = _evidence(stack.store, tmp_path)
    rig.models.chat.side_effect = [
        director.response(candidate=_payload(evidence)),
        director.response(recurring=True, supports=[e["episode_id"] for e in evidence], same_id=None),
    ]
    result = await store.review(rig.models, data_dir=tmp_path, now=NOW)
    assert result["status"] == "applied" and store.listing(tmp_path)["items"][0]["effective"]
    assert undo(store, store.snapshot()["version"], NOW)["items"] == []
    item = store.add_candidate(_payload(evidence), data_dir=tmp_path, now=NOW)
    key = item["id"]

    def act(action):
        return store.act(key, action, data_dir=tmp_path, now=NOW)

    def maintain(action):
        revision = store.snapshot()["items"][0]["revision"]
        op = dict(
            action=action,
            targets=[dict(id=key, revision=revision)],
            evidence=evidence,
            fields={**_payload(evidence), "behavior": "慢慢分享练习进度"},
            reason="相处趋势反转",
        )
        return apply(store, [op], data_dir=tmp_path, now=NOW)

    act("apply")
    maintain("revise")
    assert store.snapshot()["items"][0]["behavior"] == "慢慢分享练习进度"
    act("lock")
    with pytest.raises(ValueError):
        maintain("retire")
    assert not store.decay_stale(NOW + timedelta(days=31))
    act("unlock")
    maintain("retire")
    assert store.snapshot()["items"][0]["status"] == "lost"
    act("restore")
    manual(store, "继续主动打招呼")
    manual(store, "更愿分享内心", tier="milestone")
    assert not store.decay_stale(NOW + timedelta(days=30))
    (faded,) = store.decay_stale(NOW + timedelta(days=31))
    assert faded["status"] == "faded" and faded["id"] == key
    assert act("restore")["status"] == "active"


def test_organize_preview_apply_lock_and_undo(rig):
    store = habits(rig.memory)
    manual(store, "慢慢分享练习的进度。")
    manual(store, "慢慢分享练习进度！")
    manual(store, "慢慢分享练习的新进度。", locked=True)
    manual(store, "主动问候。主动问候。", trigger="出门")
    manual(store, "发语音", trigger="晚安")
    manual(store, "不要发语音", trigger="晚安")
    before = store.snapshot()
    plan = organize(store, now=NOW)
    assert store.snapshot() == before
    assert {op["action"] for op in plan["operations"]} == {"retire", "merge", "revise"}
    result = organize(
        store, now=NOW, dry_run=False, expected_version=plan["version"], operations=plan["operations"]
    )
    assert result["applied"] == 3
    restored = undo(store, result["version"], NOW)
    assert restored["items"][2] == before["items"][2]
    assert all(i["status"] == "active" for i in restored["items"])


async def test_read_only_ledger_director_moments_and_dialog(rig):
    stack = rig.memory
    change_entry(stack, ENTRY, NOW)
    before = ledger(stack)
    assert ENTRY["detail"] in daily_context(stack, stack.role_snapshot(NOW))
    rig.models.chat.return_value = director.response(phases=[])
    await director.draft_day(rig)
    assert ENTRY["detail"] in rig.models.chat.await_args.args[1][1]["content"]
    await rig.moments._ask("动态", {}, timeout=1, max_tokens=120)
    assert ENTRY["detail"] in rig.models.chat.await_args.args[1][1]["content"]
    assert ledger(stack) == before
    assert not render_world_ledger(stack.for_world("other"))


async def test_contact_context(contact_rig):
    stack, models, planner, _ = contact_rig
    change_entry(stack, ENTRY, contact.NOW)
    models.script = [contact.decision(False, "")]
    await planner.run_once(conversation_id="private:1", last_user_at=None, send=True)
    assert ENTRY["detail"] in models.calls[0][0]["content"]
    assert ledger(stack)["version"] == 1


def signal(stack, text, hours=1):
    key = stack.store.add_message("private:1", "user", text)
    stack.db.execute(
        "UPDATE messages SET epoch=? WHERE id=?", ((NOW - timedelta(hours=hours)).timestamp(), key)
    )


async def test_draft_boundaries_duplicate_and_dismiss(rig):
    stack = rig.memory
    signal(stack, "我们决定在一起", 49)
    signal(stack, "今天吃饭")
    assert not await arcs.detect_drafts(stack, None, NOW)
    signal(stack, "我下个月要搬到京都了")
    draft = await arcs.detect_drafts(stack, None, NOW)
    assert draft["status"] == "draft"
    assert not ledger(stack)["entries"] and not habits(stack).snapshot()["items"]
    assert not await arcs.detect_drafts(stack, None, NOW)
    assert arcs.dismiss_draft(stack, draft["id"])["status"] == "dismissed"
    assert not await arcs.detect_drafts(stack, None, NOW)
    with pytest.raises(ValueError):
        arcs.confirm_draft(stack, draft["id"])


async def test_atomic_apply_and_rollback(rig, tmp_path, monkeypatch):
    stack = rig.memory
    store = habits(stack)
    one = manual(store, "只谈练习")
    two = manual(store, "避开这个话题")
    entry = change_entry(stack, ENTRY, NOW)
    arc = arcs.create_arc(stack, "共同演出", "准备上台")
    key = arc["id"]
    arcs.append_beat(stack, key, "合奏排练")
    initial = (store.snapshot(), ledger(stack), relationship(stack), stack.state.get().relationship_score)
    writes = stack.db.scalar("SELECT total_changes()")
    plan = await arcs.preview_settlement(stack, None, key, "演出结束后说开了", NOW)
    assert stack.db.scalar("SELECT total_changes()") == writes
    plan["tag_changes"] += [
        dict(action="revise", id=one["id"], behavior="也谈演出"),
        dict(action="retire", id=two["id"], reason="不再顾虑"),
    ]
    plan["ledger_changes"].append(dict(action="archive", id=entry["id"]))
    plan["relationship_delta"] = dict(
        intimacy_delta=500, trust_delta=4, proactive_warmth_delta=7, mood_baseline_delta=2
    )
    with monkeypatch.context() as m:

        def fail(**kwargs):
            raise RuntimeError("模拟第四出口写入失败")

        m.setattr(stack.store, "add_episode", fail)
        with pytest.raises(RuntimeError):
            arcs.apply_settlement(stack, key, plan, tmp_path, NOW)
    assert initial == (
        store.snapshot(),
        ledger(stack),
        relationship(stack),
        stack.state.get().relationship_score,
    )
    assert not stack.store.pinned()
    settled = arcs.apply_settlement(stack, key, plan, tmp_path, NOW)
    assert settled["status"] == "settled"
    receipt = settled["settlement_receipt"]
    assert (
        stack.state.get().relationship_score == initial[-1] + 10
        and relationship(stack)["proactive_warmth"] == 5
    )
    assert ledger(stack)["entries"][0]["status"] == "archived"
    revised, lost, milestone = store.listing(tmp_path)["items"]
    assert revised["id"] == one["id"] and revised["behavior"] == "也谈演出"
    assert lost["status"] == "lost" and milestone["tier"] == "milestone" and milestone["effective"]
    packet = stack.store.get_episode(receipt["episode_id"])
    assert packet.source == "main_arc_milestone" and packet.pinned and packet.importance == 1
    assert stack.store.pinned()[0]["id"] == receipt["pinned_id"]
    assert arcs.rollback_settlement(stack, key, NOW)["status"] == "active"
    assert initial == (
        store.snapshot(),
        ledger(stack),
        relationship(stack),
        stack.state.get().relationship_score,
    )
    assert not stack.store.pinned() and not stack.store.get_episode(packet.id)
    assert not stack.store.search("共同演出", kind="episode")


async def test_stale_preview_and_unrelated_edits(rig, tmp_path):
    stack = rig.memory
    key = arcs.create_arc(stack, "合奏", "约定")["id"]
    plan = await arcs.preview_settlement(stack, None, key, "上台", NOW)
    arcs.append_beat(stack, key, "彩排")
    with pytest.raises(ValueError):
        arcs.apply_settlement(stack, key, plan, tmp_path, NOW)
    plan = await arcs.preview_settlement(stack, None, key, "上台", NOW)
    arcs.apply_settlement(stack, key, plan, tmp_path, NOW)
    manual(habits(stack), "保留的内容")
    change_entry(stack, ENTRY, NOW)
    arcs.rollback_settlement(stack, key, NOW)
    assert habits(stack).snapshot()["items"][0]["behavior"] == "保留的内容"
    assert ENTRY["detail"] in render_world_ledger(stack)


def test_console_rest_flow(rig):
    app = FastAPI()
    register_admin_routes(app)
    app.include_router(adaptation_router)
    app.dependency_overrides[get_context] = lambda: rig
    rig.models.is_available = lambda _: False
    signal(rig.memory, "我们决定在一起")
    with TestClient(app) as client:
        base = "/api/main-arcs"
        draft = client.post(base + "/scan").json()["draft"]
        path = base + "/" + draft["id"]
        assert client.post(path + "/confirm").json()["status"] == "active"
        assert client.post(path + "/beats", json={"note": "坦白了顾虑"}).is_success
        assert client.put(path, json={"paused": True}).json()["paused"]
        assert client.post(path + "/beats", json={"note": "暂停中"}).status_code == 409
        assert client.put(path, json={"paused": False, "title": "新的开始"}).is_success
        plan = client.post(path + "/preview", json={"climax_summary": "一起登台"}).json()
        assert client.post(path + "/settle", json={"proposal": plan}).json()["status"] == "settled"
        assert "rollback_snapshot" not in client.get(path).json()
        assert client.post(path + "/rollback").json()["status"] == "active"
        assert client.post(base, json={"title": "远行", "premise": "旅行"}).is_success
        assert len(client.get(base).json()["arcs"]) == 2
        book = base + "/ledger"
        row = client.post(book, json=ENTRY).json()
        url = book + "/" + row["id"]
        assert client.put(url, json={**ENTRY, "title": "旧琴盒"}).is_success
        assert client.post(url + "/archive").json()["status"] == "archived"
        assert client.post(url + "/restore").json()["status"] == "active"
        assert client.delete(url).is_success and client.get(book).json()["entries"] == []
        assert client.post("/api/adaptation/organize", json={}).is_success


async def test_semantic_preview_only_and_stale_version_rejected(rig):
    from app.memory.habit_maintenance import preview_organization

    store = habits(rig.memory)
    target = manual(store, "谈到困难可以稍微多说一点，具体谈谈发生了什么。")
    before = store.snapshot()
    rig.models.chat.return_value = director.response(
        operations=[
            dict(
                action="revise",
                ids=[target["id"]],
                fields={"behavior": "说出具体的难处。"},
                reason="去掉重复解释",
            )
        ]
    )
    plan = await preview_organization(store, rig.models, now=NOW)
    assert plan["changes"][0]["after"]["behavior"] == "说出具体的难处。"
    assert before == store.snapshot()
    store.act(target["id"], "lock", data_dir=rig.settings.data_dir)
    with pytest.raises(ValueError):
        organize(
            store, now=NOW, dry_run=False, expected_version=plan["version"], operations=plan["operations"]
        )


async def test_model_draft_and_locked_settlement(rig):
    stack = rig.memory
    signal(stack, "我想说清楚一直不敢告诉你的事")
    rig.models.chat.return_value = director.response(
        draft=dict(
            title="直面心结",
            premise="坦白",
            signal_summary="一直不敢告诉你的事",
            suggested_focus="听完彼此的想法",
        )
    )
    draft = await arcs.detect_drafts(stack, rig.models, NOW)
    key = arcs.confirm_draft(stack, draft["id"])["id"]
    locked = manual(habits(stack), "保留原样", locked=True)
    plan = await arcs.preview_settlement(stack, None, key, "说清楚了", NOW)
    plan["tag_changes"].append(dict(action="retire", id=locked["id"], reason="测试"))
    with pytest.raises(ValueError, match="锁定"):
        arcs.apply_settlement(stack, key, plan, rig.settings.data_dir, NOW)
    assert habits(stack).snapshot()["items"] == [locked]
    assert not stack.store.pinned() and not ledger(stack)["entries"]


def test_tag_api_lock_edit_delete_and_restore(rig):
    app = FastAPI()
    app.include_router(adaptation_router)
    app.dependency_overrides[get_context] = lambda: rig
    with TestClient(app) as client:
        root = "/api/memory/adaptation"
        item = client.post(root, json={**_payload([]), "tier": "milestone", "activate": True}).json()
        url = root + "/" + item["id"]
        assert item["weight"] == "high"
        assert client.post(url + "/action", json={"action": "lock"}).json()["locked"]
        assert client.post(url + "/action", json={"action": "delete"}).status_code == 409
        assert client.put(url, json={**_payload([]), "behavior": "换一个说法"}).json()["tier"] == "milestone"
        assert not client.post(url + "/action", json={"action": "unlock"}).json()["locked"]
        assert client.post(url + "/action", json={"action": "delete"}).is_success
        assert not client.get(root).json()["items"]
