"""接入控制服务：一条消息该不该回、回在哪个记忆分区、还算不算有额度。

把 `contacts`（谁允许）→ `worlds`（记忆放哪）→ `quota_usage`（还能用多少）
串成一次判定，是网关和管线之间唯一的接缝。

判定顺序刻意是「先拦人，再拦额度」：
  停用的对象直接静默丢弃，连日志都只记一条——不给他任何「机器人存在」的信号。
"""

from __future__ import annotations

from app.companion import rhythm
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING

from app.config import Settings
from app.core.logging import get_logger, perspective
from app.memory.contacts import Contact, ContactStore, QuotaService

if TYPE_CHECKING:
    from app.memory.stack import MemoryStack
    from app.qq.models import IncomingMessage

log = get_logger("access")


@dataclass
class AccessDecision:
    """一条消息的完整路由结果。"""

    allowed: bool
    reason: str = ""
    detail: str = ""
    contact: Contact | None = None
    world_id: str = "default"
    stack: MemoryStack | None = None

    @property
    def key(self) -> str:
        return self.contact.key if self.contact else ""


class AccessControl:
    def __init__(
        self,
        *,
        settings: Settings,
        contacts: ContactStore,
        memory: MemoryStack,
    ) -> None:
        self.settings = settings
        self.contacts = contacts
        self.memory = memory
        self.quota = QuotaService(contacts, settings)
        self.stats = {"checked": 0, "allowed": 0, "denied": 0, "overQuota": 0}

    # ================================================================ 判定
    def owner(self):
        from app.private_owner import owner
        partner = owner(self.contacts, self.settings)
        if partner and getattr(self.memory, "_lifecycle", {}).get("single_owner") and partner.world_id != self.memory.world_id:
            return None
        return partner

    def intake_world(self, message: IncomingMessage) -> str | None:
        contact = self.owner() if message.is_private else None
        if contact is None or message.user_id != contact.peer_id:
            return None
        return contact.world_id

    def resolve(self, message: IncomingMessage) -> AccessDecision:
        self.stats["checked"] += 1
        kind, peer_id = "private", message.user_id
        contact = self.owner()
        if not message.is_private or contact is None or contact.peer_id != peer_id:
            self.stats["denied"] += 1
            return AccessDecision(False, "仅接受本人的 QQ 私聊")

        verdict = self.quota.check(contact)
        if verdict.blocked:
            self.stats["overQuota"] += 1
            self._log(kind, peer_id, verdict.reason, verdict.detail)
            perspective().record(
                "额度用尽",
                body=f"对象: {contact.label}（{contact.key}）\n{verdict.detail}",
                原因=verdict.reason,
            )
            return AccessDecision(
                False, verdict.reason, verdict.detail, contact=contact, world_id=contact.world_id
            )

        self.stats["allowed"] += 1
        self.contacts.touch(kind, peer_id)
        return AccessDecision(
            True, contact=contact, world_id=contact.world_id,
            stack=self.memory.for_world(contact.world_id),
        )

    def _deny(self, kind: str, peer_id: int, reason: str, detail: str) -> AccessDecision:
        self.stats["denied"] += 1
        self._log(kind, peer_id, reason, detail)
        return AccessDecision(False, reason, detail)

    def _log(self, kind: str, peer_id: int, reason: str, detail: str) -> None:
        from app.memory.contacts import contact_key

        self.contacts.log_access(
            contact_key_value=contact_key(kind, peer_id),
            peer_id=peer_id,
            kind=kind,
            reason=reason,
            detail=detail,
        )

    # ================================================================ 记账
    def record_reply(
        self, decision: AccessDecision, *, prompt_tokens: int = 0, completion_tokens: int = 0
    ) -> None:
        if decision.contact is None:
            return
        self.quota.record(
            decision.contact, prompt_tokens=prompt_tokens, completion_tokens=completion_tokens
        )

    # ============================================================== 主动消息
    def proactive_targets(self) -> list[Contact]:
        """可以主动开口的对象。

        分对象控制：`proactive_override` 为 0 的一律不主动找他，
        为 1 的强制开，-1 的跟随全局开关。
        """
        contact = self.owner()
        if not contact or contact.proactive_override == 0 or not self.settings.proactive_enabled:
            return []
        return [contact]

    def proactive_quota(self, contact: Contact) -> int:
        """这个对象每天最多被主动找几次。0 表示用全局值。"""
        return rhythm.limit(self.settings, contact.proactive_daily_max or self.settings.proactive_daily_max)

    def stack_for(self, world_id: str) -> MemoryStack:
        return self.memory.for_world(world_id)

    # ================================================================ 概览
    def snapshot(self) -> dict[str, object]:
        partner = self.owner()
        contacts = [partner] if partner else []
        usage = self.contacts.usage_all()
        return {
            **self.stats,
            "total": len(contacts),
            "enabled": sum(1 for item in contacts if item.enabled),
            "private": sum(1 for item in contacts if item.kind == "private"),
            "group": sum(1 for item in contacts if item.kind == "group"),
            "worlds": 1,
            "openToEveryone": False,  # 白名单落库后不存在"不限"这个状态
            "todayReplies": sum(item.replies for item in usage.values()),
            "todayTokens": sum(item.total_tokens for item in usage.values()),
            "todayBlocked": sum(item.blocked_count for item in usage.values()),
            "checkedAt": datetime.now().isoformat(timespec="seconds"),
        }
