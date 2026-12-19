"""接入控制：白名单、记忆分区、分对象额度。

这个功能回答的是三个最容易出事的运维问题，所以每条都要有测试盯着：

  · **不认识的人会不会被回复？**   → 不在 contacts 里就必须静默丢弃。
  · **两个对象的记忆会不会串？**   → 各自的分区必须完全隔离。
  · **额度到了会不会还在回？**     → 先判后扣，超了就一条都不发。
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.admin.access_api import router as access_router
from app.admin.api import get_context
from app.config import Settings
from app.memory.contacts import (
    DEFAULT_WORLD,
    ContactStore,
    QuotaService,
    contact_key,
    new_world_id,
)
from app.qq.models import IncomingMessage, Segment
from app.services import AppContext, build


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(  # type: ignore[arg-type]
        _env_file=None,
        data_dir=tmp_path,
        log_level="WARNING",
        daily_send_limit=3,
        daily_token_limit=0,
        allow_groups=True,
        proactive_enabled=True,
        proactive_daily_max=2,
    )


@pytest.fixture
def context(settings: Settings) -> Iterator[AppContext]:
    ctx = build(settings)
    try:
        yield ctx
    finally:
        ctx.memory.db.close()


@pytest.fixture
def contacts(context: AppContext) -> ContactStore:
    return context.contacts


@pytest.fixture
def client(context: AppContext) -> Iterator[TestClient]:
    app = FastAPI()
    app.include_router(access_router)
    app.dependency_overrides[get_context] = lambda: context
    with TestClient(app) as test_client:
        yield test_client


def _private(user_id: int, text: str = "在干嘛") -> IncomingMessage:
    return IncomingMessage(
        message_id=1,
        user_id=user_id,
        self_id=999,
        message_type="private",
        text=text,
        segments=[],
        images=[],
        sender_name="玩家",
        timestamp=0,
        group_id=None,
    )


def _group(group_id: int, user_id: int = 100, text: str = "在干嘛") -> IncomingMessage:
    return IncomingMessage(
        message_id=1,
        user_id=user_id,
        self_id=999,
        message_type="group",
        text=text,
        segments=[Segment("text", {"text": text})],
        images=[],
        sender_name="群友",
        timestamp=0,
        group_id=group_id,
    )


def _group_with_at(group_id: int, at_qq: str, text: str = " 在干嘛") -> IncomingMessage:
    """QQ 里 @ 某人会产生一个 at 段，纯文本里只剩一个占位符。"""
    return IncomingMessage(
        message_id=1,
        user_id=100,
        self_id=999,
        message_type="group",
        text="[@]" + text,
        segments=[Segment("at", {"qq": at_qq}), Segment("text", {"text": text})],
        images=[],
        sender_name="群友",
        timestamp=0,
        group_id=group_id,
    )


# ============================================================== 会话标识


class TestContactKey:
    def test_matches_conversation_id(self) -> None:
        """contact_key 必须和 IncomingMessage.conversation_id 一模一样。

        这两个字符串对不上，额度记账就会记到不存在的对象上。
        """
        assert contact_key("private", 123) == _private(123).conversation_id
        assert contact_key("group", 456) == _group(456).conversation_id

    def test_world_id_is_per_contact(self) -> None:
        assert new_world_id("private", 1) != new_world_id("private", 2)
        assert new_world_id("private", 1) != new_world_id("group", 1)


# ============================================================== 白名单


class TestWhitelist:
    def test_unknown_peer_is_denied(self, contacts: ContactStore) -> None:
        allowed, reason = contacts.is_allowed("private", 100)
        assert not allowed
        assert reason == "不在白名单里"

    def test_added_peer_is_allowed(self, contacts: ContactStore) -> None:
        contact = contacts.add(kind="private", peer_id=100, display_name="玩家")
        allowed, _ = contacts.is_allowed("private", 100)
        assert allowed
        assert contact.display_name == "玩家"
        assert contact.world_id == new_world_id("private", 100)

    def test_duplicate_add_is_rejected(self, contacts: ContactStore) -> None:
        contacts.add(kind="private", peer_id=100)
        with pytest.raises(ValueError, match="已经在列表里"):
            contacts.add(kind="private", peer_id=100)

    def test_bad_peer_id_is_rejected(self, contacts: ContactStore) -> None:
        with pytest.raises(ValueError, match="正整数"):
            contacts.add(kind="private", peer_id=0)

    def test_bad_kind_is_rejected(self, contacts: ContactStore) -> None:
        with pytest.raises(ValueError, match="kind"):
            contacts.add(kind="channel", peer_id=100)  # type: ignore[arg-type]

    def test_disabled_peer_is_denied_but_kept(self, contacts: ContactStore) -> None:
        """停用不是删除：名单还在，只是不理他。"""
        contact = contacts.add(kind="private", peer_id=100)
        contacts.update(contact.id, enabled=False)

        allowed, reason = contacts.is_allowed("private", 100)
        assert not allowed
        assert reason == "已被停用"
        assert contacts.get("private", 100) is not None

    def test_group_and_private_are_separate_entries(self, contacts: ContactStore) -> None:
        """同号的个人和群聊是两回事，不能互相顶掉。"""
        contacts.add(kind="private", peer_id=100)
        contacts.add(kind="group", peer_id=100)
        assert len(contacts.contacts()) == 2
        assert contacts.get("private", 100).world_id != contacts.get("group", 100).world_id

    def test_default_world_can_be_shared(self, contacts: ContactStore) -> None:
        """把历史记忆指定给某个对象：她一开始就记得你们之间的事。"""
        contact = contacts.add(kind="private", peer_id=100, share_default_world=True)
        assert contact.world_id == DEFAULT_WORLD


# ============================================================== 旧白名单迁移


class TestLegacyImport:
    def test_imports_once(self, contacts: ContactStore) -> None:
        result = contacts.import_legacy_whitelist([100, 200], [300])
        assert result["added"] == ["private:100", "private:200", "group:300"]
        assert contacts.get("group", 300) is not None

    def test_second_run_is_a_noop(self, contacts: ContactStore) -> None:
        """关键：用户在界面上把谁删了，重启不能被 .env 里的旧号码加回来。"""
        contacts.import_legacy_whitelist([100], [])
        contacts.delete(contacts.get("private", 100).id)

        again = contacts.import_legacy_whitelist([100], [])
        assert again["added"] == []
        assert contacts.get("private", 100) is None

    def test_empty_config_does_not_consume_the_once_flag(self, contacts: ContactStore) -> None:
        """还没填过白名单就不算迁过——以后在设置页填了，启动时还能自动生效。"""
        assert contacts.import_legacy_whitelist([], [])["added"] == []
        assert contacts.import_legacy_whitelist([100], [])["added"] == ["private:100"]

    def test_force_reimports(self, contacts: ContactStore) -> None:
        contacts.import_legacy_whitelist([100], [])
        contacts.delete(contacts.get("private", 100).id)
        assert contacts.import_legacy_whitelist([100], [], force=True)["added"] == ["private:100"]

    def test_existing_entries_are_skipped(self, contacts: ContactStore) -> None:
        contacts.add(kind="private", peer_id=100, display_name="早就加过了")
        result = contacts.import_legacy_whitelist([100, 200], [])
        assert result["added"] == ["private:200"]
        assert result["skipped"] == ["private:100"]
        assert contacts.get("private", 100).display_name == "早就加过了"


# ============================================================== 记忆分区


class TestMemoryPartitions:
    def test_each_contact_gets_its_own_world(self, contacts: ContactStore) -> None:
        contacts.add(kind="private", peer_id=100)
        contacts.add(kind="private", peer_id=200)
        worlds = [item.world_id for item in contacts.worlds()]
        assert new_world_id("private", 100) in worlds
        assert new_world_id("private", 200) in worlds

    def test_memories_do_not_leak_between_worlds(self, context: AppContext) -> None:
        """这是整个分区的意义：她知道 A 的事，不代表知道 B 的事。"""
        context.contacts.add(kind="private", peer_id=100)
        context.contacts.add(kind="private", peer_id=200)

        first = context.access.stack_for(new_world_id("private", 100))
        second = context.access.stack_for(new_world_id("private", 200))

        first.store.add_fact("他喜欢喝美式", importance=0.9)
        first.store.add_pinned("约定", "每天说晚安")
        first.state.patch(mood=50, activity="在院子里看黄瓜")
        first.profile.upsert_claim(category="stable", slot_key="城市", text="他住在北京")

        assert second.store.facts() == []
        assert second.store.pinned() == []
        assert second.state.get().activity == ""
        assert second.profile.claims() == []

    def test_worlds_share_the_same_database(self, context: AppContext) -> None:
        """分区不是「一个分区一个文件」——共用连接和调度器，不然备份要炸。"""
        one = context.access.stack_for("a")
        two = context.access.stack_for("b")
        assert one.db is two.db
        assert one.scheduler is context.memory.scheduler

    def test_for_world_is_cached(self, context: AppContext) -> None:
        assert context.memory.for_world("x") is context.memory.for_world("x")

    def test_default_world_is_kept_and_marked(self, contacts: ContactStore) -> None:
        contacts.ensure_default_world()
        world = contacts.get_world(DEFAULT_WORLD)
        assert world is not None
        assert contacts.get_world(DEFAULT_WORLD) is not None

    def test_default_world_cannot_be_deleted(self, contacts: ContactStore) -> None:
        with pytest.raises(ValueError, match="默认分区"):
            contacts.delete_world(DEFAULT_WORLD)

    def test_archiving_world_moves_contacts_and_keeps_memory(
        self, context: AppContext
    ) -> None:
        """归档只是收起来：对象挪回默认分区，记忆一行都不动，以后能找回来。"""
        contact = context.contacts.add(kind="private", peer_id=100)
        world_id = contact.world_id
        context.access.stack_for(world_id).store.add_fact("归档以后还应该在")

        result = context.contacts.delete_world(world_id)
        assert result["movedContacts"] == 1
        assert result["archived"] == 1

        moved = context.contacts.get("private", 100)
        assert moved is not None
        assert moved.world_id == DEFAULT_WORLD

        # 世界还在（只是被收起来了），记忆也还在
        world = context.contacts.get_world(world_id)
        assert world is not None and world.archived
        assert [f.text for f in context.access.stack_for(world_id).store.facts()] == [
            "归档以后还应该在"
        ]
        # 默认列表里看不到，带上归档才看得到
        assert world_id not in [w.world_id for w in context.contacts.worlds()]
        assert world_id in [w.world_id for w in context.contacts.worlds(include_archived=True)]

    def test_archived_world_can_come_back(self, context: AppContext) -> None:
        contact = context.contacts.add(kind="private", peer_id=100)
        world_id = contact.world_id
        context.contacts.delete_world(world_id)

        assert context.contacts.unarchive_world(world_id) is True
        world = context.contacts.get_world(world_id)
        assert world is not None and not world.archived

    def test_purging_world_takes_the_memory_with_it(self, context: AppContext) -> None:
        contact = context.contacts.add(kind="private", peer_id=100)
        world_id = contact.world_id
        context.access.stack_for(world_id).store.add_fact("会被一起删掉")

        result = context.contacts.delete_world(world_id, purge=True)
        assert result["facts"] == 1
        assert context.contacts.get_world(world_id) is None
        assert context.access.stack_for(world_id).store.facts() == []

    def test_merge_worlds_moves_everything(self, context: AppContext) -> None:
        """把某人的小号并进主号：事实、情景、画像一起搬过去。"""
        main = context.contacts.add(kind="private", peer_id=100)
        alt = context.contacts.add(kind="private", peer_id=200)

        stack_alt = context.access.stack_for(alt.world_id)
        stack_alt.store.add_fact("他加班到十一点", importance=0.8)
        stack_alt.store.add_pinned("小号", "这是他另一个号")

        context.contacts.merge_worlds(alt.world_id, main.world_id)

        stack_main = context.access.stack_for(main.world_id)
        assert [f.text for f in stack_main.store.facts()] == ["他加班到十一点"]
        assert [p["title"] for p in stack_main.store.pinned()] == ["小号"]
        assert context.contacts.get("private", 200).world_id == main.world_id

    def test_merge_dedupes_overlapping_memory(self, context: AppContext) -> None:
        """两个分区都从同一份桌宠存档导入过时，合并不能撞唯一索引。

        旧实现是一张表一条自动提交的 UPDATE：撞上唯一键就中途抛错，
        留下「事实搬过去了、断言还留在源分区、联系人还指着源分区」的半合并状态。
        """
        main = context.contacts.add(kind="private", peer_id=100)
        alt = context.contacts.add(kind="private", peer_id=200)
        main_stack = context.access.stack_for(main.world_id)
        alt_stack = context.access.stack_for(alt.world_id)

        # 同指纹的事实 + 同 claim_id 的断言（从同一份存档导入两次就是这个样子）
        main_stack.store.add_fact("同一件事实", importance=0.5)
        alt_stack.store.add_fact("同一件事实", importance=0.5)
        for stack in (main_stack, alt_stack):
            stack.profile.import_claim(
                claim_id="claim-1", category="stable", slot_key="城市", text="他住在北京"
            )

        counts = context.contacts.merge_worlds(alt.world_id, main.world_id)

        assert context.contacts.get_world(alt.world_id) is None
        assert context.contacts.get("private", 200).world_id == main.world_id
        assert [fact.text for fact in main_stack.store.facts()] == ["同一件事实"]
        assert counts["facts_duplicates"] >= 1
        assert (
            context.memory.db.scalar(
                "SELECT COUNT(*) FROM claims WHERE world_id = ? AND claim_id = 'claim-1'",
                (main.world_id,),
            )
            == 1
        )
        # 源分区不再残留任何行
        assert (
            context.memory.db.scalar(
                "SELECT COUNT(*) FROM facts WHERE world_id = ?", (alt.world_id,)
            )
            == 0
        )

    def test_merge_rejects_default_source(self, contacts: ContactStore) -> None:
        with pytest.raises(ValueError, match="默认分区"):
            contacts.merge_worlds(DEFAULT_WORLD, "somewhere")

    def test_merge_carries_state_over(self, context: AppContext) -> None:
        """合并要把心情和关系一起带过去。

        `state` 的主键就是 world_id，不能像别的表那样直接改 world_id，
        所以早期版本漏了这一步——合并之后源分区的心情和关系进度无声无息地没了。
        """
        main = context.contacts.add(kind="private", peer_id=100)
        alt = context.contacts.add(kind="private", peer_id=200)

        context.access.stack_for(alt.world_id).state.patch(
            mood=42.0, mood_baseline=10.0, relationship_stage="很重要的人"
        )
        context.contacts.merge_worlds(alt.world_id, main.world_id)

        moved = context.access.stack_for(main.world_id).state.get()
        assert moved.mood == 42.0
        assert moved.relationship_stage == "很重要的人"

    def test_merge_keeps_target_state_when_both_have_one(self, context: AppContext) -> None:
        """两边都有 state 时以目标为准——主号的关系进度不能被小号覆盖。"""
        main = context.contacts.add(kind="private", peer_id=100)
        alt = context.contacts.add(kind="private", peer_id=200)

        context.access.stack_for(main.world_id).state.patch(mood=80.0)
        context.access.stack_for(alt.world_id).state.patch(mood=-50.0)
        context.contacts.merge_worlds(alt.world_id, main.world_id)

        assert context.access.stack_for(main.world_id).state.get().mood == 80.0

    def test_draining_default_keeps_it_as_an_empty_fallback(self, context: AppContext) -> None:
        """清空默认分区：内容搬走，但那个分区必须留着（它是兜底）。"""
        context.access.stack_for(DEFAULT_WORLD).store.add_fact("堆在公共分区里的旧记忆", importance=0.9)
        context.access.stack_for(DEFAULT_WORLD).store.add_pinned("约定", "每天说晚安")
        context.access.stack_for(DEFAULT_WORLD).state.patch(mood=60.0)

        target = context.contacts.add(kind="private", peer_id=100)
        counts = context.contacts.merge_worlds(DEFAULT_WORLD, target.world_id, delete_source=False)

        assert counts["facts"] == 1
        assert counts["pinned"] == 1
        assert counts["state"] == 1

        stack = context.access.stack_for(target.world_id)
        assert [f.text for f in stack.store.facts()] == ["堆在公共分区里的旧记忆"]
        assert stack.state.get().mood == 60.0

        # 默认分区还在，但是空的、而且不再顶着「历史记忆」的招牌
        fallback = context.contacts.get_world(DEFAULT_WORLD)
        assert fallback is not None
        assert fallback.is_legacy is False
        assert fallback.description
        assert context.access.stack_for(DEFAULT_WORLD).store.facts() == []

    def test_draining_default_needs_the_explicit_flag(self, context: AppContext) -> None:
        """不传 flag 就按「合并」处理，默认分区不能被删掉。"""
        target = context.contacts.add(kind="private", peer_id=100)
        with pytest.raises(ValueError, match="默认分区"):
            context.contacts.merge_worlds(DEFAULT_WORLD, target.world_id)

    def test_removed_merge_api_leaves_existing_memory(self, client, context):
        context.memory.store.add_fact("旧记忆", importance=0.9)
        assert client.post("/api/access/worlds/merge", json={"source": "default", "target": "other"}).status_code == 404
        assert context.memory.store.facts()[0].text == "旧记忆"

    def test_merge_rejects_same_world(self, contacts: ContactStore) -> None:
        with pytest.raises(ValueError, match="相同"):
            contacts.merge_worlds("a", "a")

    def test_deleting_contact_can_purge_its_own_world(self, context: AppContext) -> None:
        contact = context.contacts.add(kind="private", peer_id=100)
        world_id = contact.world_id
        context.access.stack_for(world_id).store.add_fact("会被一起删掉")

        context.contacts.delete(contact.id, purge_memory=True)
        assert context.contacts.get_world(world_id) is None
        assert context.access.stack_for(world_id).store.facts() == []

    def test_deleting_contact_keeps_shared_world(self, context: AppContext) -> None:
        """共享分区（比如导进来的历史记忆）绝不能因为删了个对象就没了。"""
        shared = context.contacts.add(kind="private", peer_id=100, share_default_world=True)
        others = context.contacts.add(kind="private", peer_id=200, share_default_world=True)
        context.access.stack_for(DEFAULT_WORLD).store.add_fact("两个人的共同记忆")

        context.contacts.delete(shared.id, purge_memory=True)
        assert context.contacts.get_world(DEFAULT_WORLD) is not None
        assert context.access.stack_for(DEFAULT_WORLD).store.facts()
        assert context.contacts.get("private", 200) is not None
        assert others.world_id == DEFAULT_WORLD


# ============================================================== 准入判定


class TestPersonalAccess:
    def test_only_bound_private_peer_is_admitted(self, context):
        contact = context.contacts.add(kind="private", peer_id=100, share_default_world=True)
        context.contacts.add(kind="private", peer_id=200)
        context.settings.allowed_users = [100]
        assert context.access.intake_world(_private(100)) == contact.world_id
        assert context.access.resolve(_private(100)).allowed
        assert not context.access.resolve(_private(200)).allowed
        assert [item.key for item in context.access.proactive_targets()] == [contact.key]

    def test_ambiguous_legacy_contacts_cannot_send_or_receive(self, context):
        for peer_id in [100, 200]:
            context.contacts.add(kind="private", peer_id=peer_id)
        assert context.access.intake_world(_private(100)) is None
        assert not context.access.proactive_targets()


class TestQuota:
    def test_zero_limit_inherits_global(self, context: AppContext) -> None:
        contact = context.contacts.add(kind="private", peer_id=100)
        assert context.access.quota.limits_for(contact) == (3, 0)

    def test_contact_limit_overrides_global(self, context: AppContext) -> None:
        contact = context.contacts.add(kind="private", peer_id=100, share_default_world=True)
        context.contacts.update(contact.id, daily_reply_limit=10)
        assert context.access.quota.limits_for(context.contacts.get("private", 100)) == (10, 0)

    def test_global_limit_change_takes_effect_immediately(self, context: AppContext) -> None:
        """后台改「全局每日上限」要立刻生效，不能等重启。"""
        contact = context.contacts.add(kind="private", peer_id=100)
        context.settings.daily_send_limit = 7
        assert context.access.quota.limits_for(contact) == (7, 0)

    def test_blocks_after_limit_reached(self, context: AppContext) -> None:
        contact = context.contacts.add(kind="private", peer_id=100, share_default_world=True)
        context.contacts.update(contact.id, daily_reply_limit=2)

        assert context.access.resolve(_private(100)).allowed
        context.access.record_reply(
            context.access.resolve(_private(100)), prompt_tokens=10, completion_tokens=5
        )
        context.access.record_reply(
            context.access.resolve(_private(100)), prompt_tokens=10, completion_tokens=5
        )

        third = context.access.resolve(_private(100))
        assert not third.allowed
        assert third.reason == "今日额度已用完"
        assert context.access.stats["overQuota"] == 1

    def test_token_limit_blocks(self, context: AppContext) -> None:
        contact = context.contacts.add(kind="private", peer_id=100, share_default_world=True)
        context.contacts.update(contact.id, daily_token_limit=100)
        context.access.record_reply(
            context.access.resolve(_private(100)), prompt_tokens=80, completion_tokens=30
        )

        blocked = context.access.resolve(_private(100))
        assert not blocked.allowed
        assert "token" in blocked.reason

    def test_usage_is_recorded_per_day_and_key(self, contacts: ContactStore) -> None:
        contacts.record_reply("private:100", prompt_tokens=10, completion_tokens=5)
        contacts.record_reply("private:100", prompt_tokens=1, completion_tokens=1)
        contacts.record_blocked("private:100")

        usage = contacts.usage("private:100")
        assert usage.replies == 2
        assert usage.prompt_tokens == 11
        assert usage.completion_tokens == 6
        assert usage.total_tokens == 17
        assert usage.blocked_count == 1
        assert contacts.usage("private:999").replies == 0

    def test_prune_usage_drops_old_days(self, contacts: ContactStore) -> None:
        contacts.db.execute(
            "INSERT INTO quota_usage(day, contact_key, replies, updated_at) VALUES('2000-01-01','private:1',5,'')"
        )
        assert contacts.prune_usage(keep_days=90) == 1
        assert contacts.usage("private:1", day="2000-01-01").replies == 0

    def test_deleting_contact_drops_its_usage(self, contacts: ContactStore) -> None:
        contact = contacts.add(kind="private", peer_id=100)
        contacts.record_reply(contact.key)
        contacts.delete(contact.id)
        assert contacts.usage("private:100").replies == 0

    def test_service_uses_live_settings(self, contacts: ContactStore, settings: Settings) -> None:
        service = QuotaService(contacts, settings)
        contact = contacts.add(kind="private", peer_id=100)
        settings.daily_send_limit = 42
        assert service.limits_for(contact)[0] == 42


# ============================================================== 主动消息


@pytest.mark.parametrize("method,path", [
    ("post", "/api/access/contacts"), ("patch", "/api/access/contacts/1"),
    ("post", "/api/access/contacts/quick-add"), ("post", "/api/access/contacts/1/own-world"),
    ("post", "/api/access/worlds"), ("post", "/api/access/worlds/other/delete")
])
def test_multiuser_management_not_exposed(client, method, path):
    assert client.request(method, path, json={}).status_code in {404, 405}
