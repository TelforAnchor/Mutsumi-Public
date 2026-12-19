"""记忆保养：不用模型的那部分家务。

归纳是「把新东西写进来」，保养是「把没用的挪走」——但**只归档，永不删除**。
用户可以随时在后台把归档的东西捞回来。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from app.core.logging import get_logger, perspective
from app.memory.profile import ProfileStore
from app.memory.state import StateStore
from app.memory.store import MemoryStore

log = get_logger("memory.maintenance")


@dataclass
class MaintenanceReport:
    messages_pruned: int = 0
    facts_archived: int = 0
    facts_restored: int = 0
    candidates_promoted: int = 0
    logs_pruned: int = 0
    details: list[str] = field(default_factory=list)

    def summary_line(self) -> str:
        return (
            f"裁剪消息 {self.messages_pruned}，归档事实 {self.facts_archived}，"
            f"候选转正 {self.candidates_promoted}，清理日志 {self.logs_pruned}"
        )


class MemoryMaintenance:
    def __init__(self, store: MemoryStore, profile: ProfileStore, state: StateStore) -> None:
        self.store = store
        self.profile = profile
        self.state = state

    # ------------------------------------------------------------------ 每日
    def run_daily(self) -> MaintenanceReport:
        report = MaintenanceReport()

        # 1. 归档低价值事实（永不删除）
        report.facts_archived = self.archive_stale_facts()

        # 2. 候选画像转正（纯规则，不花 token）
        report.candidates_promoted = self.profile.promote_candidates(batch_id="maintenance")

        # 3. 保留完整证据链
        report.messages_pruned = 0  # 永久保留消息，便于逐条核验证据引用。

        # 4. 清理两块只增不减的日志表。群聊每句没被叫到的消息都会写一行 access_log，
        #    主动消息每 20 分钟一行 proactive_log；不清理的话 SQLite 会一直长。
        report.logs_pruned = self.prune_logs()

        # 心情回归**不在这里**。它原来挂在这一步（每天 04:30 一次），而衰减曲线是
        # 按小时设计的（rate=0.15/小时），一天跑一次的结果是 factor 直接饱和到 1，
        # 心情一步跳回基线；而且它拿被 patch 顶掉的 updated_at 反推经过时间，
        # 经常直接 return 0 什么都不做。现在归「生活推进」任务管，每半小时走一小步。
        # 见 LifeSimulator.drift_mood。

        report.details = [report.summary_line()]
        perspective().record("记忆保养", body=report.summary_line())
        log.info("记忆保养完成: %s", report.summary_line())
        return report

    # ------------------------------------------------------------------ 单项
    def prune_logs(self, *, keep_days: int = 30) -> int:
        """按保留期裁剪访问日志与主动消息日志。返回删除的行数。

        `access_log` 是全局表（没有分区），`proactive_log` 按分区记。
        两者都只用于「为什么没回」这类排障，留 30 天足够。
        """
        cutoff = datetime.now().timestamp() - keep_days * 86400
        removed = 0
        removed += self.store.db.execute(
            "DELETE FROM access_log WHERE epoch < ?", (cutoff,)
        ).rowcount or 0
        removed += self.store.db.execute(
            "DELETE FROM proactive_log WHERE world_id = ? AND epoch < ?",
            (self.store.world_id, cutoff),
        ).rowcount or 0
        return removed

    def archive_stale_facts(self, *, min_age_days: int = 60, importance_below: float = 0.28) -> int:
        cutoff = (datetime.now().timestamp() - min_age_days * 86400)
        iso_cutoff = datetime.fromtimestamp(cutoff).isoformat(timespec="seconds")
        cursor = self.store.db.execute(
            "UPDATE facts SET archived = 1"
            " WHERE world_id = ? AND archived = 0 AND pinned = 0"
            " AND importance < ? AND hit_count = 0 AND created_at < ?",
            (self.store.world_id, importance_below, iso_cutoff),
        )
        count = cursor.rowcount or 0
        if count:
            self.store.db.bump_revision()
        return count

    def restore_archived_facts(self, *, older_than_days: int = 0) -> int:
        cursor = self.store.db.execute(
            "UPDATE facts SET archived = 0 WHERE world_id = ? AND archived = 1",
            (self.store.world_id,),
        )
        del older_than_days
        count = cursor.rowcount or 0
        if count:
            self.store.db.bump_revision()
        return count

    # ------------------------------------------------------------------ 统计
    def health(self) -> dict[str, object]:
        store = self.store
        total_facts = int(
            store.db.scalar("SELECT COUNT(*) FROM facts WHERE world_id = ?", (store.world_id,), default=0)
        )
        archived = int(
            store.db.scalar(
                "SELECT COUNT(*) FROM facts WHERE world_id = ? AND archived = 1",
                (store.world_id,),
                default=0,
            )
        )
        without_embedding = int(
            store.db.scalar(
                "SELECT COUNT(*) FROM facts WHERE world_id = ? AND embedding IS NULL AND archived = 0",
                (store.world_id,),
                default=0,
            )
        )
        pending = int(
            store.db.scalar(
                "SELECT COUNT(*) FROM messages WHERE world_id = ? AND consolidated = 0"
                " AND role IN ('user','assistant')",
                (store.world_id,),
                default=0,
            )
        )
        return {
            "factsTotal": total_facts,
            "factsArchived": archived,
            "factsWithoutEmbedding": without_embedding,
            "messagesPendingConsolidation": pending,
            "profile": self.profile.counts(),
            "indexRows": store.index_stats(),
        }
