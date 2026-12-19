"""事件网关：把 OneBot 事件归一化成 IncomingMessage，并做准入过滤。

准入规则（v1）：
  · 只处理 post_type=message
  · 只接受主人的私聊，群聊不进入处理队列
  · 忽略自己发的消息、忽略空消息
通过准入的消息会先经过**防抖聚合**再交给处理函数。

防抖（debounce）是「像真人」的关键一环：真人发消息经常是连发两三条
（「在吗」→「那个」→「我想问你个事」）。逐条抢答会显得像客服，
等几秒合并成一轮再回才自然。
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from app.config import Settings
from app.core.logging import get_logger
from app.qq.client import OneBotClient
from app.qq.models import (
    IncomingMessage,
    Segment,
    collect_images,
    extract_reply_to,
    parse_segments,
    segments_to_text,
)

log = get_logger("qq.gateway")

MessageHandler = Callable[[IncomingMessage], Awaitable[None]]


@dataclass
class _Pending:
    """一轮正在等待合并的消息。"""

    messages: list[IncomingMessage] = field(default_factory=list)
    timer: asyncio.Task[None] | None = None

    def merged(self) -> IncomingMessage:
        """把连发的几条合成一条：正文按换行拼接，段与图片合并。

        **只合并同一个人的消息**。早先按会话编号做防抖键，群里两个人前后脚说话
        会被并成一条，而且整条消息归到**先说那个人的** `user_id` 上：
        回复时用错了身份、`group_memory_account` 的判定也会串。
        防抖是为了「等这个人把话说完」，不是「等这个群凑够几个人」。
        """
        first = self.messages[0]
        if len(self.messages) == 1:
            return first

        segments: list[Segment] = []
        texts: list[str] = []
        images = []
        for message in self.messages:
            segments.extend(message.segments)
            if message.text.strip():
                texts.append(message.text.strip())
            images.extend(message.images)

        latest = self.messages[-1]
        return IncomingMessage(
            message_id=latest.message_id,
            user_id=first.user_id,
            self_id=first.self_id,
            message_type=first.message_type,
            group_id=first.group_id,
            sub_type=first.sub_type,
            text="\n".join(texts),
            segments=segments,
            images=images,
            sender_name=first.sender_name,
            timestamp=first.timestamp,
            reply_to=first.reply_to or latest.reply_to,
            raw=latest.raw,
            receipt_ids=[receipt for m in self.messages for receipt in m.receipt_ids],
        )


class Gateway:
    def __init__(self, client: OneBotClient, settings: Settings) -> None:
        self.client = client
        self.settings = settings
        self._handler: MessageHandler | None = None
        self._pending: dict[str, _Pending] = {}
        self._intake: Callable[[IncomingMessage], bool] | None = None
        self._quiescing = False
        self._active: set[asyncio.Task] = set()
        self._conversation_locks: dict[str, asyncio.Lock] = {}
        self.stats = {"received": 0, "accepted": 0, "rejected": 0, "merged": 0}

    def bind(self, handler: MessageHandler) -> None:
        self._handler = handler

    @property
    def busy(self) -> bool:
        return bool(self._pending or self._active)

    def bind_intake(self, callback: Callable[[IncomingMessage], bool]) -> None:
        self._intake = callback

    def quiesce(self) -> None:
        self._quiescing = True
        self.cancel_pending()

    async def drain(self, timeout: float = 30.0) -> None:
        tasks = set(self._active)
        if not tasks:
            return
        _, pending = await asyncio.wait(tasks, timeout=timeout)
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)

    def install(self) -> None:
        self.client.on("message", self._on_message)

    async def flush(self) -> None:
        """立刻把还在等待窗口里的消息交出去（关停时用，别把用户的话吞了）。"""
        for conversation_id in list(self._pending):
            pending = self._pending.pop(conversation_id, None)
            if pending is None:
                continue
            if pending.timer is not None:
                pending.timer.cancel()
            await self._dispatch(pending.merged())

    # ------------------------------------------------------------------ intake
    async def _on_message(self, payload: dict[str, Any]) -> None:
        if not getattr(self.settings,"qq_channel_enabled",True):
            return
        self.stats["received"] += 1
        try:
            message = self._normalize(payload)
        except Exception:
            log.exception("消息归一化失败")
            self.stats["rejected"] += 1
            return

        if message is None:
            self.stats["rejected"] += 1
            return

        reason = self._reject_reason(message)
        if reason:
            self.stats["rejected"] += 1
            log.debug("忽略来自 %s 的消息：%s", message.user_id, reason)
            return

        if self._intake is not None and not self._intake(message):
            self.stats["rejected"] += 1
            return
        if self._quiescing:
            return
        self.stats["accepted"] += 1
        log.info(
            "← [%s] %s(%s): %s",
            message.conversation_id,
            message.sender_name or "?",
            message.user_id,
            message.display_text(),
        )

        delay = max(0.0, float(self.settings.debounce_seconds))
        if delay <= 0:
            await self._dispatch(message)
            return
        self._enqueue(message, delay)

    # ------------------------------------------------------------------ 防抖
    @staticmethod
    def _pending_key(message: IncomingMessage) -> str:
        """防抖的归并单位是「这个会话里的这一个人」。

        不能只用 `conversation_id`：群里 A、B 前后脚说话会被并成一条，
        而且归到先说话那个人的身份上（见 `_Pending.merged` 的说明）。
        """
        return f"{message.conversation_id}|{message.user_id}"

    def _enqueue(self, message: IncomingMessage, delay: float) -> None:
        key = self._pending_key(message)
        pending = self._pending.get(key)
        if pending is None:
            pending = _Pending()
            self._pending[key] = pending

        pending.messages.append(message)

        # 每来一条就重置计时器：等他真的停下来再回
        if pending.timer is not None:
            pending.timer.cancel()
        pending.timer = asyncio.create_task(self._release(key, delay), name=f"debounce-{key}")

    async def _release(self, key: str, delay: float) -> None:
        try:
            await asyncio.sleep(delay)
        except asyncio.CancelledError:
            return
        pending = self._pending.pop(key, None)
        if pending is None:
            return
        merged = pending.merged()
        if len(pending.messages) > 1:
            self.stats["merged"] += len(pending.messages) - 1
            log.info("（合并了 %d 条消息）→ %s", len(pending.messages), merged.display_text())
        await self._dispatch(merged)

    async def _dispatch(self, message: IncomingMessage) -> None:
        if self._handler is None:
            log.warning("没有绑定消息处理函数，消息被丢弃")
            return
        if self._quiescing:
            return
        task = asyncio.current_task()
        if task is not None:
            self._active.add(task)
        try:
            # 防抖只合并一段输入；同一会话整轮推理也必须有序，避免后问先答。
            lock = self._conversation_locks.setdefault(message.conversation_id, asyncio.Lock())
            async with lock:
                await self._handler(message)
        finally:
            if task is not None:
                self._active.discard(task)

    def cancel_pending(self) -> None:
        for pending in self._pending.values():
            if pending.timer is not None:
                pending.timer.cancel()
        self._pending.clear()

    # --------------------------------------------------------------- normalize
    def _normalize(self, payload: dict[str, Any]) -> IncomingMessage | None:
        if payload.get("post_type") != "message":
            return None

        if payload.get("message_type", "private") != "private" or payload.get("group_id"):
            return None

        raw_message = payload.get("message")
        if raw_message is None:
            raw_message = payload.get("raw_message", "")

        segments = parse_segments(raw_message)
        for segment in segments:
            segment.source_message_id = int(payload.get("message_id") or 0)
        user_id = int(payload.get("user_id") or 0)
        self_id = int(payload.get("self_id") or self.client.self_id or 0)

        if user_id == 0:
            return None
        if self_id and user_id == self_id:
            return None  # 自己发的不处理

        sender = payload.get("sender") or {}
        sender_name = str(sender.get("card") or sender.get("nickname") or "")

        return IncomingMessage(
            message_id=int(payload.get("message_id") or 0),
            user_id=user_id,
            self_id=self_id,
            message_type="private",
            sub_type=str(payload.get("sub_type") or ""),
            text=segments_to_text(segments),
            segments=segments,
            images=collect_images(segments),
            sender_name=sender_name,
            timestamp=int(payload.get("time") or time.time()),
            reply_to=extract_reply_to(segments),
            raw=payload,
        )

    # ---------------------------------------------------------------- filters
    def _reject_reason(self, message: IncomingMessage) -> str | None:
        """只做**结构性**过滤。

        白名单、停用、额度这些**策略**判定已经搬到 `app/access.py`——
        因为那需要查数据库，而且判定结果还要带出「用哪个记忆分区」。
        网关只负责协议层的事。
        """
        if not message.text and not message.images:
            return "空消息"
        return None


_ = contextlib
