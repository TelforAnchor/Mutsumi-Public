"""仓储层：消息、情景、事实、固定记忆、状态、画像断言。"""

from __future__ import annotations

import pytest

from app.memory.db import Database
from app.memory.profile import (
    STATUS_CANDIDATE,
    STATUS_CONFIRMED,
    STATUS_SUPERSEDED,
    ProfileStore,
)
from app.memory.state import StateStore, mood_label, stage_for
from app.memory.store import MemoryStore


class TestDatabase:
    def test_schema_created(self, db: Database) -> None:
        stats = db.stats()
        assert stats["messages"] == 0
        assert stats["facts"] == 0
        assert stats["revision"] == 0

    def test_revision_bumps(self, db: Database) -> None:
        assert db.bump_revision() == 1
        assert db.bump_revision() == 2
        assert db.revision() == 2

    def test_vacuum_runs(self, db: Database) -> None:
        db.vacuum()

    def test_nested_write_commits_both_layers(self, db: Database) -> None:
        """嵌套事务必须真的能跑。

        旧实现每层都发 `BEGIN`，嵌套时会抛
        `cannot start a transaction within a transaction`——而文档当时写着
        "嵌套调用是安全的"。一个逻辑操作调用另一个逻辑操作就会踩到，
        所以这条测试盯的是"能嵌套"这件事本身。
        """
        with db.write() as outer:
            outer.execute("INSERT INTO meta(key, value) VALUES('nest_a', '1')")
            with db.write() as inner:
                inner.execute("INSERT INTO meta(key, value) VALUES('nest_b', '2')")
        assert db.get_meta("nest_a") == "1"
        assert db.get_meta("nest_b") == "2"

    def test_outer_failure_rolls_back_everything(self, db: Database) -> None:
        """外层失败时，内层已经 SAVEPOINT 提交的内容也要一起回滚。"""
        with pytest.raises(RuntimeError), db.write() as outer:
            outer.execute("INSERT INTO meta(key, value) VALUES('kept', 'yes')")
            with db.write() as inner:
                inner.execute("INSERT INTO meta(key, value) VALUES('dropped', 'no')")
            raise RuntimeError("外层炸了")

        assert db.get_meta("kept") is None
        assert db.get_meta("dropped") is None

    def test_inner_write_failure_outer_commits(self, db: Database) -> None:
        """外层捕获了内层的异常时，外层已经写下的内容要保留。"""
        with db.write() as outer:
            outer.execute("INSERT INTO meta(key, value) VALUES('kept', 'yes')")
            with pytest.raises(ValueError), db.write() as inner:
                inner.execute("INSERT INTO meta(key, value) VALUES('dropped', 'no')")
                raise ValueError("内层炸了")
        assert db.get_meta("kept") == "yes"
        assert db.get_meta("dropped") is None

    def test_depth_resets_after_error(self, db: Database) -> None:
        """失败之后深度要归零，否则下一次 write 会以为还在事务里。"""
        with pytest.raises(RuntimeError), db.write():
            raise RuntimeError("boom")
        assert db._depth == 0
        with db.write() as conn:
            conn.execute("INSERT INTO meta(key, value) VALUES('after', 'ok')")
        assert db.get_meta("after") == "ok"

    def test_write_around_store_methods_works(self, store: MemoryStore) -> None:
        """`db.write()` 里可以调用会自增版本的仓储方法。

        `add_fact` / `add_episode` / 画像更新 都会调 `bump_revision()`。
        它要是自己发 BEGIN，外面一包事务就炸——所以它必须走同一套嵌套逻辑。
        """
        with store.db.write():
            store.add_fact("包在事务里的事实")
            store.add_episode(day="2026-10-14", time_of_day="", title="t", summary="s")
        assert store.count_facts() == 1
        assert store.db.revision() >= 2


class TestMessages:
    def test_add_and_read(self, store: MemoryStore) -> None:
        store.add_message("private:1", "user", "在干嘛")
        store.add_message("private:1", "assistant", "练琴。")
        recent = store.recent_messages("private:1")
        assert [m.role for m in recent] == ["user", "assistant"]
        assert recent[0].content == "在干嘛"

    def test_ordering_is_chronological(self, store: MemoryStore) -> None:
        for index in range(5):
            store.add_message("private:1", "user", f"消息{index}")
        recent = store.recent_messages("private:1", limit=3)
        assert [m.content for m in recent] == ["消息2", "消息3", "消息4"]

    def test_conversations_are_isolated(self, store: MemoryStore) -> None:
        store.add_message("private:1", "user", "A")
        store.add_message("private:2", "user", "B")
        assert len(store.recent_messages("private:1")) == 1
        assert store.recent_messages("private:1")[0].content == "A"

    def test_unconsolidated_flow(self, store: MemoryStore) -> None:
        ids = [store.add_message("private:1", "user", f"m{i}") for i in range(3)]
        assert len(store.unconsolidated_messages()) == 3
        store.mark_consolidated(ids)
        assert store.unconsolidated_messages() == []

    def test_last_message_epoch(self, store: MemoryStore) -> None:
        assert store.last_message_epoch("private:1") is None
        store.add_message("private:1", "user", "hi")
        assert store.last_message_epoch("private:1") is not None

    def test_unverified_consolidated_messages_are_preserved(self, store: MemoryStore) -> None:
        keep = store.add_message("private:1", "user", "未归纳")
        old = store.add_message("private:1", "user", "已归纳")
        store.mark_consolidated([old])
        store.db.execute("UPDATE messages SET epoch = 0 WHERE id = ?", (old,))

        removed = store.prune_messages(keep_days=1)
        assert removed == 0
        remaining = store.recent_messages("private:1")
        assert [m.id for m in remaining] == [keep, old]


class TestMostRecentConversation:
    def test_none_when_empty(self, store: MemoryStore) -> None:
        assert store.most_recent_conversation() is None

    def test_returns_latest_private_conversation(self, store: MemoryStore) -> None:
        store.add_message("private:111", "user", "早")
        store.add_message("private:222", "user", "晚")
        assert store.most_recent_conversation() == "private:222"

    def test_ignores_non_private_conversations(self, store: MemoryStore) -> None:
        """导入的桌宠对话放在 pet:import 里，不能当成发送目标。"""
        store.add_message("pet:import", "user", "很久以前的一句话")
        assert store.most_recent_conversation() is None

    def test_ignores_assistant_only(self, store: MemoryStore) -> None:
        store.add_message("private:111", "assistant", "自言自语")
        assert store.most_recent_conversation() is None

    def test_private_0_is_still_returned(self, store: MemoryStore) -> None:
        # 这里只保证 SQL 行为；过滤 QQ 0 是调用方的责任（见 active_conversation）
        store.add_message("private:0", "user", "x")
        assert store.most_recent_conversation() == "private:0"


class TestFacts:
    def test_add_and_dedupe(self, store: MemoryStore) -> None:
        first_id, created = store.add_fact("他住在北京", importance=0.6)
        assert created
        second_id, created_again = store.add_fact("他住在北京。", importance=0.4)
        assert not created_again
        assert second_id == first_id
        assert store.count_facts() == 1

    def test_duplicate_boosts_importance(self, store: MemoryStore) -> None:
        fact_id, _ = store.add_fact("他喜欢吉他", importance=0.5)
        store.add_fact("他喜欢吉他", importance=0.5)
        fact = store.get_fact(fact_id)
        assert fact is not None
        assert fact.importance > 0.5

    def test_reinforcing_fact_fills_missing_embedding(self, store: MemoryStore) -> None:
        """重复出现时要把「这次才带来的」字段补上。

        导入的那批事实当年没算向量；之后同一句再被归纳到，旧实现只 +importance，
        embedding/tags/来源情景全丢——回填任务只补 NULL，这些就永远补不进来。
        """
        fact_id, created = store.add_fact("他去年搬来过一次")
        assert created
        episode_id = store.add_episode(
            day="2026-10-14", time_of_day="晚上", title="搬家", summary="聊到去年搬家"
        )

        same_id, created_again = store.add_fact(
            "他去年搬来过一次", tags=["搬家"], embedding=[0.5, 0.25, 0.125],
            source_episode_id=episode_id,
        )
        assert same_id == fact_id
        assert not created_again

        row = store.db.query_one(
            "SELECT LENGTH(embedding) AS n, tags_json, source_episode_id FROM facts WHERE id = ?",
            (fact_id,),
        )
        assert row is not None
        assert row["n"] and row["n"] > 0, "向量没被补上"
        assert "搬家" in (row["tags_json"] or "")
        assert row["source_episode_id"] == episode_id

    def test_empty_text_ignored(self, store: MemoryStore) -> None:
        fact_id, created = store.add_fact("   ")
        assert (fact_id, created) == (0, False)

    def test_update_and_archive(self, store: MemoryStore) -> None:
        fact_id, _ = store.add_fact("旧内容", importance=0.3)
        assert store.update_fact(fact_id, text="新内容", importance=1.5)
        fact = store.get_fact(fact_id)
        assert fact is not None
        assert fact.text == "新内容"
        # 重要度被夹到 0..1
        assert fact.importance == 1.0

        assert store.update_fact(fact_id, archived=True)
        assert store.count_facts() == 0
        assert store.count_facts(include_archived=True) == 1

    def test_delete(self, store: MemoryStore) -> None:
        fact_id, _ = store.add_fact("待删除")
        assert store.delete_fact(fact_id)
        assert store.get_fact(fact_id) is None

    def test_paging_and_order(self, store: MemoryStore) -> None:
        for index in range(5):
            store.add_fact(f"事实{index}", importance=index / 10)
        page = store.facts(limit=2, offset=0, order="importance")
        assert len(page) == 2
        assert page[0].importance >= page[1].importance

    def test_add_fact_survives_lost_race(
        self, store: MemoryStore, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """「先查再插」之间被别人插了同指纹时，退化成「已存在」而不是崩掉。

        桌宠同步跑在 worker 线程里，和事件循环共用同一个连接；两个线程同时
        碰到同一句新事实时，后插的那个会撞 UNIQUE 索引，整轮同步直接 error。
        """
        store.add_fact("同一件事实")
        original = store.db.query_one
        state = {"first": True}

        def flaky(sql: str, params: tuple = ()) -> object:
            if "SELECT id, importance FROM facts" in sql and state["first"]:
                state["first"] = False
                return None  # 假装读取那一刻还没有
            return original(sql, params)

        monkeypatch.setattr(store.db, "query_one", flaky)

        fact_id, created = store.add_fact("同一件事实")

        assert created is False
        assert store.count_facts() == 1
        assert store.get_fact(fact_id) is not None

    def test_update_to_duplicate_text_reports_clearly(self, store: MemoryStore) -> None:
        """把正文改成与另一条完全相同时，给一句人话而不是数据库异常。"""
        store.add_fact("alpha")
        second, _ = store.add_fact("beta")

        with pytest.raises(ValueError, match="完全相同"):
            store.update_fact(second, text="alpha")

        assert store.count_facts() == 2


class TestEpisodes:
    def test_add_and_read(self, store: MemoryStore) -> None:
        episode_id = store.add_episode(
            day="2026-10-14",
            time_of_day="晚上",
            title="聊了冬天",
            summary="他说要准备入冬了。",
            user_state="有点累",
            tags=["季节", "日常"],
            importance=0.6,
        )
        episode = store.get_episode(episode_id)
        assert episode is not None
        assert episode.title == "聊了冬天"
        assert episode.tags == ["季节", "日常"]

    def test_update_reindexes(self, store: MemoryStore) -> None:
        episode_id = store.add_episode(day="2026-10-14", time_of_day="", title="旧标题", summary="旧摘要")
        store.update_episode(episode_id, title="新标题")
        hits = store.search("新标题", kind="episode")
        assert [row_id for row_id, _ in hits] == [episode_id]

    def test_delete(self, store: MemoryStore) -> None:
        episode_id = store.add_episode(day="2026-10-14", time_of_day="", title="t", summary="s")
        assert store.delete_episode(episode_id)
        assert store.get_episode(episode_id) is None

    def test_update_clamps_and_truncates(self, store: MemoryStore) -> None:
        """编辑情景也要夹边界：重要度 0..1、标题/摘要长度与写入路径一致。"""
        episode_id = store.add_episode(day="2026-10-14", time_of_day="", title="t", summary="s")

        store.update_episode(
            episode_id, importance=3.5, title="长" * 200, summary="内" * 2000
        )

        episode = store.get_episode(episode_id)
        assert episode is not None
        assert episode.importance == 1.0
        assert len(episode.title) <= 60
        assert len(episode.summary) <= 800

    def test_recent_episodes_reports_archived(self, store: MemoryStore) -> None:
        """归档标记必须回传。

        界面「包含已归档」靠它区分；拿不到就一律当未归档，
        用户改个错字再保存，会把归档状态一起写回 false（静默取消归档）。
        """
        episode_id = store.add_episode(day="2026-10-14", time_of_day="", title="已归档", summary="s")
        store.update_episode(episode_id, archived=True)

        archived = store.recent_episodes(include_archived=True)
        assert [item.id for item in archived] == [episode_id]
        assert archived[0].archived is True
        # 默认（不含归档）查询里不该出现
        assert store.recent_episodes() == []


class TestSearch:
    def test_chinese_two_char_query(self, store: MemoryStore) -> None:
        store.add_fact("今天是个大晴天，心情还不错")
        store.add_fact("昨天在院子里摘了黄瓜")
        hits = store.search("晴天")
        assert len(hits) == 1

    def test_multi_word_query_ranks(self, store: MemoryStore) -> None:
        target, _ = store.add_fact("下周三要交实习报告")
        store.add_fact("今天吃了拉面")
        hits = dict(store.search("实习报告"))
        assert target in hits

    def test_no_match(self, store: MemoryStore) -> None:
        store.add_fact("今天是个大晴天")
        assert store.search("量子力学") == []

    def test_single_char_falls_back_to_like(self, store: MemoryStore) -> None:
        store.add_fact("今天是个大晴天")
        hits = store.search("晴")
        assert len(hits) == 1

    def test_index_tracks_deletes(self, store: MemoryStore) -> None:
        fact_id, _ = store.add_fact("会被删掉的内容")
        assert store.index_stats() == 1
        store.delete_fact(fact_id)
        assert store.index_stats() == 0

    def test_other_worlds_cannot_crowd_out_this_one(self, db: Database) -> None:
        """词法检索必须先按分区过滤再取前 N 名。

        索引表没有 world 列，旧实现全库查完再在 Python 里按分区筛：
        别的分区如果有 80 条以上命中，本分区唯一的那条会被 LIMIT 直接截掉，
        表现是「她完全不记得这件事」。
        """
        mine = MemoryStore(db, "w_mine")
        other = MemoryStore(db, "w_other")

        # 本分区这条更长 → bm25 排名更差；别的分区 90 条短句都会排在它前面
        target, _ = mine.add_fact("明天要交实习报告，另外还得准备答辩的材料和演示文稿")
        for index in range(90):
            other.add_fact(f"实习报告{index}")

        hits = dict(mine.search("实习报告", limit=5))
        assert target in hits


class TestPinned:
    def test_crud(self, store: MemoryStore) -> None:
        pinned_id = store.add_pinned("他叫小林", "25 岁，北京人", priority=200)
        items = store.pinned()
        assert len(items) == 1
        assert items[0]["title"] == "他叫小林"

        store.update_pinned(pinned_id, body="25 岁，在北京上学")
        assert store.pinned()[0]["body"] == "25 岁，在北京上学"

        assert store.delete_pinned(pinned_id)
        assert store.pinned() == []

    def test_priority_order(self, store: MemoryStore) -> None:
        store.add_pinned("低", "x", priority=1)
        store.add_pinned("高", "y", priority=999)
        assert store.pinned()[0]["title"] == "高"


class TestState:
    def test_defaults_created_on_first_read(self, state: StateStore) -> None:
        current = state.get()
        assert current.mood == 0.0
        assert current.relationship_stage == "刚认识"

    def test_patch_clamps_mood(self, state: StateStore) -> None:
        assert state.patch(mood=500).mood == 100.0
        assert state.patch(mood=-500).mood == -100.0

    def test_relationship_stage_follows_score(self, state: StateStore) -> None:
        assert state.patch(relationship_score=35).relationship_stage == "会主动开口的人"
        assert state.patch(relationship_score=100).relationship_stage == "心里唯一的那个位置"

    def test_explicit_stage_is_respected(self, state: StateStore) -> None:
        updated = state.patch(relationship_score=5, relationship_stage="自定义阶段")
        assert updated.relationship_stage == "自定义阶段"

    def test_mood_drift_toward_baseline(self, state: StateStore) -> None:
        state.patch(mood=80, mood_baseline=0)
        state.apply_mood_drift(hours=5, rate=0.2)
        assert state.get().mood < 80

    def test_nudge_and_affection(self, state: StateStore) -> None:
        state.nudge_mood(20)
        assert state.get().mood == 20
        state.add_affection(5)
        assert state.get().relationship_score == 5

    def test_status_line_contains_fields(self, state: StateStore) -> None:
        state.patch(mood=30, activity="练琴", attitude="在意", keywords="静室", recent_note="很安静")
        line = state.status_line()
        for fragment in ("心情：", "正在做：练琴", "关键词：静室", "近况：很安静"):
            assert fragment in line

    def test_labels(self) -> None:
        assert mood_label(90) == "少见的轻快"
        assert mood_label(-90) == "很低落"
        assert stage_for(0) == "刚认识"


class TestProfileClaims:
    def test_explicit_claim_confirmed_immediately(self, profile: ProfileStore) -> None:
        outcome = profile.upsert_claim(
            category="stable",
            slot_key="城市",
            text="他住在北京",
            evidence_quote="我在北京",
            evidence_kind="explicit",
        )
        assert outcome.action == "created"
        assert outcome.claim is not None
        assert outcome.claim.status == STATUS_CONFIRMED
        assert outcome.claim.confirmed_reason == "explicit_user_statement"

    def test_compressed_claim_starts_as_candidate(self, profile: ProfileStore) -> None:
        outcome = profile.upsert_claim(
            category="recent", slot_key="实习", text="他在忙实习", evidence_kind="compression"
        )
        assert outcome.claim is not None
        assert outcome.claim.status == "candidate"

    def test_same_slot_different_text_supersedes(self, profile: ProfileStore) -> None:
        first = profile.upsert_claim(category="recent", slot_key="实习", text="他下周开始实习")
        second = profile.upsert_claim(category="recent", slot_key="实习", text="他已经实习两周了")

        assert second.action == "superseded"
        assert second.superseded_claim_id == first.claim_id

        old = profile.get_claim(first.claim_id)
        assert old is not None
        # 旧断言不删除，只标记 —— 改口必须可追溯
        assert old.status == STATUS_SUPERSEDED
        assert old.superseded_by == second.claim_id
        assert len(profile.claims(include_superseded=True)) == 2
        assert len(profile.claims()) == 1

    def test_candidate_does_not_supersede_confirmed(self, profile: ProfileStore) -> None:
        """压缩摘要猜出来的说法不能顶掉用户亲口确认的事实。

        旧行为：同槽位任何新文本都会把旧断言标成 superseded，于是归纳里一句
        「他现在在武汉上学」就能让 prompt 里只剩「（待确认）」的新说法，
        「他住在北京」从他的画像里消失。
        """
        confirmed = profile.upsert_claim(
            category="stable", slot_key="城市", text="他住在北京", evidence_kind="explicit"
        )
        guessed = profile.upsert_claim(
            category="stable", slot_key="城市", text="他现在在武汉上学", evidence_kind="compression"
        )

        old = profile.get_claim(confirmed.claim_id)
        assert old is not None
        assert old.status == STATUS_CONFIRMED
        # 猜测照样留痕，只是不改写已确认的那条
        assert guessed.claim is not None
        assert guessed.claim.status == STATUS_CANDIDATE
        assert "北京" in profile.render_for_prompt()

    def test_explicit_statement_still_supersedes(self, profile: ProfileStore) -> None:
        """用户亲口改口时，旧断言该让位。"""
        first = profile.upsert_claim(
            category="stable", slot_key="城市", text="他住在北京", evidence_kind="explicit"
        )
        second = profile.upsert_claim(
            category="stable", slot_key="城市", text="他搬到武汉了", evidence_kind="explicit"
        )

        assert second.action == "superseded"
        old = profile.get_claim(first.claim_id)
        assert old is not None
        assert old.status == STATUS_SUPERSEDED
        assert "武汉" in profile.render_for_prompt()

    def test_candidate_replaces_candidate(self, profile: ProfileStore) -> None:
        """candidate 之间照旧互相取代（没有谁更权威）。"""
        first = profile.upsert_claim(
            category="recent", slot_key="实习", text="他刚开始实习", evidence_kind="compression"
        )
        second = profile.upsert_claim(
            category="recent", slot_key="实习", text="他已经实习两周", evidence_kind="compression"
        )

        assert second.action == "superseded"
        old = profile.get_claim(first.claim_id)
        assert old is not None and old.status == STATUS_SUPERSEDED

    def test_imported_claim_updates_propagate(self, profile: ProfileStore) -> None:
        """同一个 claimId 再导入时要更新，而不是被 IGNORE 掉。

        桌宠那边会改主意：把「他喜欢喝咖啡」改成「他讨厌咖啡」，或把 confirmed
        标成 forgotten。早先 `INSERT OR IGNORE` 让这些变化永远同步不过来，
        报告还显示 status=ok、imported=0 + 「重复启动是正常现象」。
        """
        assert profile.import_claim(
            claim_id="claim-x",
            category="stable",
            slot_key="饮品",
            text="他喜欢喝咖啡",
            status=STATUS_CONFIRMED,
        )

        # 同 id、不同正文与状态 —— 不算「新增」，但必须落库
        assert not profile.import_claim(
            claim_id="claim-x",
            category="stable",
            slot_key="饮品",
            text="他讨厌咖啡",
            status="forgotten",
        )

        claim = profile.get_claim("claim-x")
        assert claim is not None
        assert claim.text == "他讨厌咖啡"
        assert claim.status == "forgotten"

    def test_identical_import_is_a_noop(self, profile: ProfileStore) -> None:
        profile.import_claim(
            claim_id="claim-y", category="stable", slot_key="饮品", text="他喜欢茶"
        )
        revision = profile.db.revision()
        assert not profile.import_claim(
            claim_id="claim-y", category="stable", slot_key="饮品", text="他喜欢茶"
        )
        assert profile.db.revision() == revision

    def test_same_text_reinforces(self, profile: ProfileStore) -> None:
        first = profile.upsert_claim(category="stable", slot_key="城市", text="他住在北京")
        second = profile.upsert_claim(category="stable", slot_key="城市", text="他住在北京。")
        assert second.action == "reinforced"
        assert second.claim is not None
        assert second.claim.support_score == 2
        assert second.claim_id == first.claim_id

    def test_candidate_promotes_after_reinforcement(self, profile: ProfileStore) -> None:
        profile.upsert_claim(category="recent", slot_key="作息", text="他睡得很晚", evidence_kind="compression")
        outcome = profile.upsert_claim(
            category="recent", slot_key="作息", text="他睡得很晚", evidence_kind="compression"
        )
        assert outcome.action == "promoted"
        assert outcome.claim is not None
        assert outcome.claim.status == STATUS_CONFIRMED
        assert outcome.claim.confirmed_reason == "reinforced"

    def test_evidence_ledger_records_quotes(self, profile: ProfileStore) -> None:
        outcome = profile.upsert_claim(
            category="boundary",
            slot_key="忌口",
            text="他不吃香菜",
            evidence_quote="我不吃香菜的",
        )
        ledger = profile.evidence_for(outcome.claim_id)
        assert len(ledger) == 1
        assert ledger[0].evidence_quote == "我不吃香菜的"
        assert ledger[0].evidence_kind == "explicit"

    def test_edit_vote_and_status(self, profile: ProfileStore) -> None:
        outcome = profile.upsert_claim(category="stable", slot_key="城市", text="他住在北京")
        claim_id = outcome.claim_id

        assert profile.edit_claim(claim_id, text="他住在武汉")
        assert profile.get_claim(claim_id).text == "他住在武汉"  # type: ignore[union-attr]

        profile.vote(claim_id, support=2)
        assert profile.get_claim(claim_id).support_score == 3  # type: ignore[union-attr]

        assert profile.set_status(claim_id, "forgotten")
        assert profile.get_claim(claim_id).status == "forgotten"  # type: ignore[union-attr]

    def test_delete_removes_evidence_too(self, profile: ProfileStore) -> None:
        outcome = profile.upsert_claim(category="stable", slot_key="城市", text="他住在北京")
        profile.delete_claim(outcome.claim_id)
        assert profile.get_claim(outcome.claim_id) is None
        assert profile.evidence_for(outcome.claim_id) == []


class TestCandidatePool:
    def test_reinforcement_accumulates(self, profile: ProfileStore) -> None:
        first = profile.add_candidate(category="stable", text="他喜欢吉他", slot_key="爱好")
        second = profile.add_candidate(category="stable", text="他喜欢吉他", slot_key="爱好")
        assert first == second
        assert profile.candidates()[0].reinforcement == 2

    def test_promote(self, profile: ProfileStore) -> None:
        profile.add_candidate(category="stable", text="他喜欢吉他", slot_key="爱好")
        profile.add_candidate(category="stable", text="他喜欢吉他", slot_key="爱好")
        assert profile.promote_candidates() == 1
        assert profile.candidates() == []
        assert any(claim.text == "他喜欢吉他" for claim in profile.claims())

    def test_promoted_claim_is_confirmed(self, profile: ProfileStore) -> None:
        """转正要真的转正：claim 状态必须是 confirmed。

        旧行为：只调 `upsert_claim(evidence_kind="compression")`，生成的是 candidate，
        候选行却已标成 promoted 不再出现——两边都说自己赢了，实际什么都没确认。
        """
        for _ in range(2):
            profile.add_candidate(category="stable", text="他喜欢吉他", slot_key="爱好")

        assert profile.promote_candidates() == 1

        confirmed = [claim for claim in profile.claims(status=STATUS_CONFIRMED)]
        assert [claim.text for claim in confirmed] == ["他喜欢吉他"]
        assert confirmed[0].confirmed_reason == "promoted_from_candidates"

    def test_promote_does_not_override_confirmed_claim(self, profile: ProfileStore) -> None:
        """槽位已有用户亲口确认的说法时，候选不能顶掉它。"""
        profile.upsert_claim(
            category="stable", slot_key="城市", text="他住在北京", evidence_kind="explicit"
        )
        for _ in range(2):
            profile.add_candidate(category="stable", text="他在武汉上学", slot_key="城市")

        profile.promote_candidates()

        confirmed = [claim.text for claim in profile.claims(status=STATUS_CONFIRMED)]
        assert confirmed == ["他住在北京"]

    def test_below_threshold_not_promoted(self, profile: ProfileStore) -> None:
        profile.add_candidate(category="stable", text="也许吧", slot_key="x")
        assert profile.promote_candidates() == 0


class TestPromptRendering:
    def test_render_groups_by_category(self, profile: ProfileStore) -> None:
        profile.upsert_claim(category="stable", slot_key="城市", text="他住在北京")
        profile.upsert_claim(category="boundary", slot_key="忌口", text="他不吃香菜")
        rendered = profile.render_for_prompt()
        assert "【稳定的】" in rendered
        assert "【边界与雷区】" in rendered
        assert "城市：他住在北京" in rendered

    def test_pinned_claims_sort_first(self, profile: ProfileStore) -> None:
        profile.upsert_claim(category="stable", slot_key="A", text="普通")
        pinned = profile.upsert_claim(category="stable", slot_key="B", text="重要")
        profile.edit_claim(pinned.claim_id, pinned=True)
        rendered = profile.render_for_prompt()
        assert rendered.index("B：重要") < rendered.index("A：普通")

    def test_empty_profile(self, profile: ProfileStore) -> None:
        assert profile.render_for_prompt() == ""

    def test_counts(self, profile: ProfileStore) -> None:
        profile.upsert_claim(category="stable", slot_key="城市", text="他住在北京")
        counts = profile.counts()
        assert counts["byCategory"]["stable"] == 1
        assert counts["byStatus"]["confirmed"] == 1
