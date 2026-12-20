"""检索、保养、备份。"""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

import pytest

from app.memory.backup import BackupManager
from app.memory.db import Database
from app.memory.maintenance import MemoryMaintenance
from app.memory.profile import ProfileStore
from app.memory.retrieval import RetrievalResult, Retriever, _renormalize
from app.memory.stack import render_recall_block
from app.memory.state import StateStore
from app.memory.store import MemoryStore


@pytest.fixture
def retriever(store: MemoryStore, profile: ProfileStore, state: StateStore) -> Retriever:
    return Retriever(store, profile, state)


@pytest.fixture
def maintenance(store: MemoryStore, profile: ProfileStore, state: StateStore) -> MemoryMaintenance:
    return MemoryMaintenance(store, profile, state)


class TestWeightRenormalisation:
    def test_drops_semantic_and_rescales(self) -> None:
        weights = {"semantic": 0.35, "lexical": 0.20, "importance": 0.20, "recency": 0.15, "history": 0.10}
        result = _renormalize(weights, drop="semantic")
        assert "semantic" not in result
        assert pytest.approx(sum(result.values()), abs=1e-9) == 1.0

    def test_all_zero_falls_back(self) -> None:
        assert _renormalize({"semantic": 1.0}, drop="semantic") == {"importance": 1.0}


class TestRetrievalWithoutEmbedder:
    async def test_dimension_mismatch_degrades_to_lexical(
        self, store: MemoryStore, profile: ProfileStore, state: StateStore
    ) -> None:
        """老向量维度与当前模型不一致时，跳过语义分而不是整轮崩掉。

        换 embedding 模型/供应商后维度会变（如 1536 → 1024）。旧实现直接
        `vstack` + `matmul`，抛 ValueError 又被调用方吞成空结果——
        表现是「她突然把一切都忘了」。
        """

        async def embed(texts: list[str]) -> list[list[float]]:
            return [[0.1] * 4 for _ in texts]  # 当前模型：4 维

        retriever = Retriever(store, profile, state, embedder=embed)
        store.add_fact("下周三要交实习报告", importance=0.9, embedding=[0.5] * 8)  # 旧向量：8 维

        result = await retriever.retrieve("实习报告")

        assert result.facts, "词法命中不该因为向量维度不符而丢失"
        assert "实习报告" in result.facts[0].text

    async def test_returns_lexical_hits(self, retriever: Retriever, store: MemoryStore) -> None:
        store.add_fact("下周三要交实习报告", importance=0.7)
        store.add_fact("他今天吃了拉面", importance=0.2)
        result = await retriever.retrieve("实习报告")
        assert result.facts
        assert "实习报告" in result.facts[0].text

    async def test_works_with_no_data(self, retriever: Retriever) -> None:
        result = await retriever.retrieve("随便说点什么")
        assert result.is_empty()
        assert result.debug["factPool"] == 0

    async def test_works_with_empty_query(self, retriever: Retriever, store: MemoryStore) -> None:
        store.add_fact("他喜欢吉他")
        result = await retriever.retrieve("")
        assert result.facts  # 没有查询词时退化为「最近 + 重要」

    async def test_semantic_weight_is_redistributed(self, retriever: Retriever, store: MemoryStore) -> None:
        store.add_fact("普通内容")
        result = await retriever.retrieve("普通")
        assert result.debug["semantic"] is False
        assert "semantic" not in result.debug["weights"]
        # debug 里的权重是四舍五入到 3 位的，所以给一点余量
        assert abs(sum(result.debug["weights"].values()) - 1.0) < 0.01


class TestRanking:
    async def test_importance_breaks_ties(self, retriever: Retriever, store: MemoryStore) -> None:
        store.add_fact("内容甲", importance=0.1)
        store.add_fact("内容乙", importance=0.9)
        result = await retriever.retrieve("")
        assert result.facts[0].text == "内容乙"

    async def test_pinned_fact_ranks_first(self, retriever: Retriever, store: MemoryStore) -> None:
        store.add_fact("很新的东西", importance=0.1)
        pinned_id, _ = store.add_fact("被钉住的东西", importance=0.1)
        store.update_fact(pinned_id, pinned=True)
        result = await retriever.retrieve("")
        assert result.facts[0].text == "被钉住的东西"

    async def test_pinned_memory_always_injected(self, retriever: Retriever, store: MemoryStore) -> None:
        store.add_pinned("他叫小林", "25 岁")
        result = await retriever.retrieve("完全无关的话")
        assert len(result.pinned) == 1
        assert result.pinned[0]["title"] == "他叫小林"

    async def test_profile_always_injected(
        self, retriever: Retriever, profile: ProfileStore
    ) -> None:
        profile.upsert_claim(category="stable", slot_key="城市", text="他住在北京")
        result = await retriever.retrieve("无关")
        assert "北京" in result.profile_text

    async def test_hit_count_recorded(self, retriever: Retriever, store: MemoryStore) -> None:
        fact_id, _ = store.add_fact("会被命中的事实", importance=0.5)
        await retriever.retrieve("命中")
        fact = store.get_fact(fact_id)
        assert fact is not None
        assert fact.hit_count == 1

    async def test_recency_favours_recent(self, retriever: Retriever, store: MemoryStore) -> None:
        old_id, _ = store.add_fact("很久以前的事", importance=0.5)
        store.add_fact("刚刚发生的事", importance=0.5)
        old_stamp = (datetime.now() - timedelta(days=300)).isoformat(timespec="seconds")
        store.db.execute("UPDATE facts SET created_at = ? WHERE id = ?", (old_stamp, old_id))
        result = await retriever.retrieve("")
        assert result.facts[0].text == "刚刚发生的事"


class TestBudget:
    async def test_fact_limit_respected(self, retriever: Retriever, store: MemoryStore) -> None:
        for index in range(30):
            store.add_fact(f"事实内容第{index}条", importance=0.5)
        result = await retriever.retrieve("", fact_limit=3)
        assert len(result.facts) == 3

    async def test_token_budget_truncates(self, retriever: Retriever, store: MemoryStore) -> None:
        for _ in range(30):
            store.add_fact("这是一条很长很长的记忆内容" * 5, importance=0.5)
        result = await retriever.retrieve("", fact_limit=30, budget_tokens=200)
        assert len(result.facts) < 30
        assert sum(item.estimated_tokens() for item in result.facts) <= 260

    async def test_episodes_have_their_own_quota(self, retriever: Retriever, store: MemoryStore) -> None:
        for index in range(10):
            store.add_episode(
                day="2026-10-14",
                time_of_day="晚上",
                title=f"第{index}次聊天",
                summary="聊了些日常",
                importance=0.5,
            )
        result = await retriever.retrieve("", episode_limit=2)
        assert len(result.episodes) == 2


class TestSemanticPath:
    async def test_uses_embedder_when_present(
        self, store: MemoryStore, profile: ProfileStore, state: StateStore
    ) -> None:
        calls: list[list[str]] = []

        async def embedder(texts: list[str]) -> list[list[float]]:
            calls.append(list(texts))
            return [[1.0, 0.0, 0.0] for _ in texts]

        retriever = Retriever(store, profile, state, embedder=embedder)
        store.add_fact("无关内容甲", importance=0.5, embedding=[1.0, 0.0, 0.0])
        store.add_fact("无关内容乙", importance=0.5, embedding=[0.0, 1.0, 0.0])

        result = await retriever.retrieve("任意查询")
        assert calls  # 查询被向量化了
        assert result.debug["semantic"] is True
        assert result.facts[0].text == "无关内容甲"

    async def test_embedder_failure_degrades_gracefully(
        self, store: MemoryStore, profile: ProfileStore, state: StateStore
    ) -> None:
        async def broken(texts: list[str]) -> list[list[float]]:
            raise RuntimeError("上游 502")

        retriever = Retriever(store, profile, state, embedder=broken)
        store.add_fact("还是会返回的事实", importance=0.9)
        result = await retriever.retrieve("事实")
        assert result.facts
        assert result.debug["semantic"] is False


class TestRenderBlock:
    async def test_includes_all_sections(
        self,
        retriever: Retriever,
        store: MemoryStore,
        profile: ProfileStore,
        state: StateStore,
    ) -> None:
        store.add_pinned("约定", "每天晚上说晚安")
        profile.upsert_claim(category="stable", slot_key="城市", text="他住在北京")
        store.add_fact("他要交实习报告", importance=0.8)
        state.patch(activity="练琴")

        result = await retriever.retrieve("实习")
        block = render_recall_block(result, state.status_line())
        assert "【你此刻的状态】" in block
        assert "【你绝不会忘的事】" in block
        assert "【你记得的关于他的事】" in block
        assert "【你现在想起来的事】" in block
        assert "每天晚上说晚安" in block
        assert "练琴" in block
        assert "不要照搬复述" in block

    async def test_empty_result_renders_only_state(self, state: StateStore) -> None:
        block = render_recall_block(RetrievalResult(), state.status_line())
        assert "【你此刻的状态】" in block
        assert "【你绝不会忘的事】" not in block
        assert "【你现在想起来的事】" not in block

    async def test_episodes_are_dated(self, store: MemoryStore, state: StateStore) -> None:
        store.add_episode(
            day="2026-10-14", time_of_day="晚上", title="聊了冬天", summary="他说要入冬了"
        )
        block = render_recall_block(RetrievalResult(), state.status_line())
        assert "【你此刻的状态】" in block


class TestMaintenance:
    def test_prune_logs_drops_old_rows(self, maintenance: MemoryMaintenance, store: MemoryStore) -> None:
        """两块只增不减的日志表必须按保留期裁剪。

        `access_log` 每句没叫到她的群消息都会写一行；`proactive_log` 每 20 分钟一行。
        不清理的话 SQLite 会一直长，而且删掉联系人之后旧的拦截记录还赖在界面里。
        """
        old_epoch = datetime.now().timestamp() - 40 * 86400
        store.db.execute(
            "INSERT INTO access_log(iso, epoch, contact_key, peer_id, kind, reason, detail)"
            " VALUES(?,?,?,?,?,?,?)",
            ("2020-01-01T00:00:00", old_epoch, "group:1", 1, "group", "旧记录", ""),
        )
        store.db.execute(
            "INSERT INTO proactive_log(world_id, iso, epoch, trigger, intent, decision, text)"
            " VALUES(?,?,?,?,?,?,?)",
            (store.world_id, "2020-01-01T00:00:00", old_epoch, "t", "i", "sent", "旧主动消息"),
        )

        removed = maintenance.prune_logs(keep_days=30)

        assert removed >= 2
        assert store.db.scalar("SELECT COUNT(*) FROM access_log", default=0) == 0
        assert store.db.scalar(
            "SELECT COUNT(*) FROM proactive_log WHERE world_id = ?", (store.world_id,), default=0
        ) == 0

    def test_prune_logs_keeps_recent_rows(self, maintenance: MemoryMaintenance, store: MemoryStore) -> None:
        now = datetime.now().timestamp()
        store.db.execute(
            "INSERT INTO proactive_log(world_id, iso, epoch, trigger, intent, decision, text)"
            " VALUES(?,?,?,?,?,?,?)",
            (store.world_id, "2026-01-01T00:00:00", now, "t", "i", "sent", "刚发的"),
        )
        assert maintenance.prune_logs(keep_days=30) == 0
        assert store.db.scalar(
            "SELECT COUNT(*) FROM proactive_log WHERE world_id = ?", (store.world_id,), default=0
        ) == 1

    def test_archives_low_value_old_facts(self, maintenance: MemoryMaintenance, store: MemoryStore) -> None:
        stale_id, _ = store.add_fact("很久以前的琐事", importance=0.1)
        fresh_id, _ = store.add_fact("刚发生的小事", importance=0.1)
        old_stamp = (datetime.now() - timedelta(days=200)).isoformat(timespec="seconds")
        store.db.execute("UPDATE facts SET created_at = ? WHERE id = ?", (old_stamp, stale_id))

        archived = maintenance.archive_stale_facts()
        assert archived == 1
        assert store.get_fact(stale_id).archived  # type: ignore[union-attr]
        assert not store.get_fact(fresh_id).archived  # type: ignore[union-attr]

    def test_pinned_facts_never_archived(self, maintenance: MemoryMaintenance, store: MemoryStore) -> None:
        fact_id, _ = store.add_fact("被钉住的老事实", importance=0.1)
        store.update_fact(fact_id, pinned=True)
        old_stamp = (datetime.now() - timedelta(days=400)).isoformat(timespec="seconds")
        store.db.execute("UPDATE facts SET created_at = ? WHERE id = ?", (old_stamp, fact_id))
        maintenance.archive_stale_facts()
        assert not store.get_fact(fact_id).archived  # type: ignore[union-attr]

    def test_restore_archived(self, maintenance: MemoryMaintenance, store: MemoryStore) -> None:
        fact_id, _ = store.add_fact("会被归档的", importance=0.1)
        store.update_fact(fact_id, archived=True)
        assert maintenance.restore_archived_facts() == 1
        assert store.count_facts() == 1

    def test_daily_report_runs(self, maintenance: MemoryMaintenance) -> None:
        report = maintenance.run_daily()
        assert "裁剪消息" in report.summary_line()

    def test_health_shape(self, maintenance: MemoryMaintenance, store: MemoryStore) -> None:
        store.add_fact("一条事实")
        store.add_message("private:1", "user", "一句话")
        health = maintenance.health()
        assert health["factsTotal"] == 1
        assert health["messagesPendingConsolidation"] == 1
        assert "profile" in health


class TestBackup:
    @pytest.fixture
    def manager(self, tmp_path: Path, store: MemoryStore, profile: ProfileStore, state: StateStore) -> BackupManager:
        return BackupManager(
            db=store.db,
            store=store,
            profile=profile,
            state=state,
            backups_dir=tmp_path / "backups",
            data_dir=tmp_path,
        )

    def test_backup_creates_gzip(self, manager: BackupManager, store: MemoryStore) -> None:
        store.add_fact("要被备份的事实")
        path = manager.backup(reason="test")
        assert path.exists()
        assert path.suffix == ".gz"
        assert path.stat().st_size > 0
        # 中间未压缩文件必须被清掉
        assert not path.with_suffix("").with_suffix(".db").exists()

    def test_backup_is_restorable(self, manager: BackupManager, store: MemoryStore, db: Database, tmp_path: Path) -> None:
        store.add_fact("恢复后应该还在")
        path = manager.backup(reason="test")
        manager.restore(path, safety_backup=False)
        # 重开连接验证内容
        reopened = Database(db.path)
        try:
            assert reopened.scalar("SELECT COUNT(*) FROM facts") == 1
        finally:
            reopened.close()

    def test_restore_keeps_database_usable(self, manager: BackupManager, store: MemoryStore) -> None:
        """恢复之后原连接必须还能用。

        恢复会先 close() 再替换文件。若不在替换后重开连接，进程里之后每一个
        查询都会报 `Cannot operate on a closed database`——而接口返回的是「恢复成功」。
        这条测试盯的是「同一个 db 对象还能不能继续读写」。
        """
        store.add_fact("恢复前的旧事实")
        path = manager.backup(reason="test")
        store.add_fact("恢复后应该消失的事实")

        manager.restore(path, safety_backup=False)

        assert store.count_facts() == 1
        store.add_fact("恢复后新写的事实")
        assert store.count_facts() == 2

    def test_restore_rejects_non_database_file(self, manager: BackupManager, tmp_path: Path) -> None:
        """镜像 JSON 不是数据库，绝不能用来覆盖 live 库。"""
        mirror = tmp_path / "mirror.json"
        mirror.write_text('{"schemaVersion": 1}', encoding="utf-8")

        with pytest.raises(ValueError):
            manager.restore(mirror, safety_backup=False)
        # 库没被碰过，连接也还活着
        assert manager.db.query("SELECT 1")

    def test_mirror_export_has_manifest(self, manager: BackupManager, store: MemoryStore, profile: ProfileStore) -> None:
        store.add_fact("镜像里的事实", importance=0.8)
        store.add_pinned("约定", "说晚安")
        profile.upsert_claim(category="stable", slot_key="城市", text="他住在北京")
        store.add_episode(day="2026-10-14", time_of_day="晚上", title="聊了天", summary="随便聊")

        mirror, manifest = manager.export_mirror()
        assert mirror.exists() and manifest.exists()

        import json

        payload = json.loads(mirror.read_text(encoding="utf-8"))
        assert payload["schemaVersion"] == 1
        assert payload["stats"]["facts"] == 1
        assert payload["stats"]["episodes"] == 1
        assert payload["stats"]["claims"] == 1
        assert payload["worlds"][0]["pinned"][0]["title"] == "约定"

        meta = json.loads(manifest.read_text(encoding="utf-8"))
        assert len(meta["mirrorSha256"]) == 64
        assert meta["revision"] == payload["revision"]
        assert meta["counts"]["memoryWeight"] == payload["stats"]["memoryWeight"]

    def test_mirror_exports_every_world(self, manager: BackupManager, store: MemoryStore) -> None:
        """镜像必须覆盖所有分区，不能只导 default。

        线上真实数据都在 `private_1000000001` 这类分区里，`default` 是空的。
        只导一个分区时，导出出来的是一份「成功」但内容为空（或残缺）的镜像，
        等真要用它搬家时才发现记忆全没了。
        """
        store.add_fact("default 分区的事实")
        other = "w_other"
        store.db.execute(
            "INSERT INTO worlds(world_id, name, kind, created_at, updated_at)"
            " VALUES(?,?,?,?,?)",
            (other, "另一个人", "private", "2026-10-14T00:00:00", "2026-10-14T00:00:00"),
        )
        store.db.execute(
            "INSERT INTO facts(world_id, text, importance, tags_json, created_at, fingerprint)"
            " VALUES(?,?,?,?,?,?)",
            (other, "另一个分区的事实", 0.5, "[]", "2026-10-14T00:00:00", "fp-other"),
        )

        payload = manager.build_mirror_payload()

        world_ids = {item["worldId"] for item in payload["worlds"]}  # type: ignore[index]
        assert world_ids == {"default", other}
        assert payload["stats"]["facts"] == 2  # type: ignore[index]
        entry = next(item for item in payload["worlds"] if item["worldId"] == other)  # type: ignore[index]
        assert [fact["text"] for fact in entry["facts"]] == ["另一个分区的事实"]

    def test_mirror_exported_utc_is_utc(self, manager: BackupManager, store: MemoryStore) -> None:
        payload = manager.build_mirror_payload()
        stamp = str(payload["exportedUtc"])
        assert stamp.endswith("Z")
        # 本地时间被标成 UTC 会差 8 小时；这里只要求它离「现在的 UTC」很近
        from datetime import UTC, datetime

        parsed = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
        assert abs((datetime.now(UTC) - parsed).total_seconds()) < 120

    def test_list_and_overview(self, manager: BackupManager, store: MemoryStore) -> None:
        store.add_fact("x")
        manager.backup(reason="a")
        manager.backup(reason="b")
        entries = manager.list_backups()
        assert len(entries) == 2
        overview = manager.overview()
        assert overview["count"] == 2
        assert overview["latest"] is not None

    def test_prune_keeps_recent(self, manager: BackupManager, store: MemoryStore, tmp_path: Path) -> None:
        from app.memory import backup as backup_module

        store.add_fact("x")
        for index in range(backup_module.KEEP_RECENT):
            path = manager.backups_dir / f"mutsumi-2026010{index}-000000-test.db.gz"
            path.write_bytes(b"fake")
            # 造出不同的时间戳
            import os

            stamp = datetime.now().timestamp() - index * 86400
            os.utime(path, (stamp, stamp))
        assert manager.prune() == 0  # <= KEEP_RECENT 全部保留

    def test_prune_removes_beyond_retention(self, manager: BackupManager) -> None:
        from app.memory import backup as backup_module

        # 保留窗口内的会被留档；造一份两年前的应当被删
        old = manager.backups_dir / "mutsumi-20200101-000000-old.db.gz"
        old.write_bytes(b"fake")
        import os

        stamp = (datetime.now() - timedelta(days=800)).timestamp()
        os.utime(old, (stamp, stamp))

        fresh = [
            manager.backups_dir / f"mutsumi-20260101-{index:06d}-x.db.gz" for index in range(backup_module.KEEP_RECENT + 5)
        ]
        for index, path in enumerate(fresh):
            path.write_bytes(b"fake")
            stamp = (datetime.now() - timedelta(hours=index)).timestamp()
            os.utime(path, (stamp, stamp))

        manager.prune()
        assert not old.exists()

    def test_prune_removes_old_mirror_json(self, manager: BackupManager) -> None:
        """镜像 JSON 也要按保留期清。

        每份约 700KB，而且永远不会被「恢复」，留着只是占盘。
        早先 prune 只 glob `.db.gz`，备份目录会被镜像慢慢撑大。
        """
        import os

        mirror = manager.backups_dir / "mutsumi-mirror-20200101-000000.json"
        manifest = manager.backups_dir / "mutsumi-mirror-manifest-20200101-000000.json"
        for path in (mirror, manifest):
            path.write_text("{}", encoding="utf-8")
            stamp = (datetime.now() - timedelta(days=800)).timestamp()
            os.utime(path, (stamp, stamp))

        for index in range(3):
            fresh = manager.backups_dir / f"mutsumi-mirror-2099010{index + 1}-000000.json"
            fresh_manifest = manager.backups_dir / f"mutsumi-mirror-manifest-2099010{index + 1}-000000.json"
            for path in (fresh, fresh_manifest):
                path.write_text("{}", encoding="utf-8")
                stamp = datetime.now().timestamp() - (2 - index) * 60
                os.utime(path, (stamp, stamp))

        manager.prune()

        assert not mirror.exists()
        assert not manifest.exists()
        assert (manager.backups_dir / "mutsumi-mirror-20990103-000000.json").exists()
        assert (manager.backups_dir / "mutsumi-mirror-manifest-20990103-000000.json").exists()


class TestTimestampFormats:
    """库里混着 naive / 带偏移 / 带 Z 三种时间写法，检索都不能崩。

    导入带 `+08:00` 的 createdAt 之后，`_age_days` 拿 naive now 相减会抛 TypeError，
    又被检索层吞成空结果——表现就是「一整轮记忆全没了」。
    """

    async def test_offset_aware_created_at_does_not_break_recall(
        self, retriever: Retriever, store: MemoryStore
    ) -> None:
        fact_id, _ = store.add_fact("带时区的时间", importance=0.5)
        store.db.execute(
            "UPDATE facts SET created_at = ? WHERE id = ?",
            ("2026-10-01T00:00:00+08:00", fact_id),
        )

        result = await retriever.retrieve("带时区")

        assert result.facts
        assert "带时区" in result.facts[0].text

    async def test_z_suffix_created_at_does_not_break_recall(
        self, retriever: Retriever, store: MemoryStore
    ) -> None:
        fact_id, _ = store.add_fact("UTC 标记的时间", importance=0.5)
        store.db.execute(
            "UPDATE facts SET created_at = ? WHERE id = ?",
            ("2026-10-01T00:00:00Z", fact_id),
        )

        result = await retriever.retrieve("UTC")

        assert result.facts


class TestEpisodeThoughts:
    async def test_thoughts_are_rendered_with_summary(
        self, retriever: Retriever, store: MemoryStore
    ) -> None:
        store.add_episode(
            day="2026-10-22",
            time_of_day="中午",
            title="一起吃饭",
            summary="他说今天很累，我陪他坐了一会儿。",
            thoughts="其实我想让他多休息，但没说出来。",
            tags=["日常"],
        )

        result = await retriever.retrieve("吃饭", episode_limit=1)

        assert result.episodes
        assert "没说出来" not in result.episodes[0].text
        result = await retriever.retrieve("一起吃饭时你心里怎么想的？", episode_limit=1)
        assert "当时的我" in result.episodes[0].text
        assert "没说出来" in result.episodes[0].text
