"""发送层：把「一句话」变成「像人打出来的几条消息」。

三件事，都关乎「像不像人」：
  1. 打字延迟 —— 发出前先等一段与字数正相关、带上限的随机时间
  2. 多气泡   —— 长回复拆成几条，条与条之间留出自然间隔
  3. 安全阀   —— 每日总量硬上限，超出直接拒绝发送
"""

from __future__ import annotations

import asyncio
import contextlib
import random
import re
import uuid
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from app.config import Settings
from app.core.clock import jitter_ms
from app.core.logging import get_logger, perspective
from app.core.ratelimit import DailyBudget
from app.qq.client import OneBotClient
from app.qq.models import Segment

log = get_logger("qq.sender")

# 句末标点：中文优先，兼顾英文
_SENTENCE_END = re.compile(r"(?<=[。！？!?…])\s*")
_SOFT_BREAK = re.compile(r"(?<=[，,、；;：:])\s*")
_MD_PATTERNS = (
    (re.compile(r"\*\*(.+?)\*\*"), r"\1"),
    (re.compile(r"(?<!\*)\*(?!\s)(.+?)(?<!\s)\*(?!\*)"), r"\1"),
    (re.compile(r"__(.+?)__"), r"\1"),
    (re.compile(r"`{1,3}(.+?)`{1,3}"), r"\1"),
    (re.compile(r"^#{1,6}\s*", re.MULTILINE), ""),
    (re.compile(r"^\s*[-*+]\s+", re.MULTILINE), ""),
    (re.compile(r"^\s*>\s?", re.MULTILINE), ""),
)


@dataclass(slots=True, frozen=True)
class Recipient:
    """收件人。私聊与群聊只差一个字段。"""

    user_id: int = 0
    group_id: int | None = None

    @property
    def is_group(self) -> bool:
        return self.group_id is not None

    @property
    def conversation_id(self) -> str:
        return f"group:{self.group_id}" if self.is_group else f"private:{self.user_id}"

    @classmethod
    def from_conversation_id(cls, conversation_id: str) -> Recipient:
        """把 "private:123" / "group:456" 还原成收件人。

        主动消息只知道会话标识（它来自数据库），需要这条路回来。
        """
        kind, _, raw = conversation_id.partition(":")
        try:
            value = int(raw)
        except ValueError as exc:
            raise ValueError(f"无法解析会话标识: {conversation_id}") from exc
        return cls(group_id=value) if kind == "group" else cls(user_id=value)


def sanitize_outgoing(text: str) -> str:
    """去掉 QQ 不渲染的 markdown 痕迹，规整空白。"""
    out = text.replace("\r\n", "\n").replace("\r", "\n")
    for pattern, repl in _MD_PATTERNS:
        out = pattern.sub(repl, out)
    out = re.sub(r"\n{3,}", "\n\n", out)
    out = re.sub(r"[ \t]{2,}", " ", out)
    return out.strip()


def split_bubbles(text: str, *, max_bubbles: int, target_len: int = 60, hard_len: int = 130) -> list[str]:
    """把长文本拆成若干条「自然」的气泡。

    先按句末标点切，再贪心合并到接近 target_len；超长句再按逗号软切；
    最后按 max_bubbles 截断（多出来的并入最后一条，避免丢字）。
    """
    text = text.strip()
    if not text:
        return []
    if len(text) <= hard_len:
        return [text]

    units: list[str] = [unit for unit in _SENTENCE_END.split(text) if unit.strip()]
    if len(units) == 1:
        units = [unit for unit in _SOFT_BREAK.split(text) if unit.strip()] or [text]

    bubbles: list[str] = []
    current = ""
    for unit in units:
        if len(unit) > hard_len and not current:
            # 单个超长句：按硬长度切
            for i in range(0, len(unit), hard_len):
                bubbles.append(unit[i : i + hard_len])
            continue
        if current and len(current) + len(unit) > target_len:
            bubbles.append(current)
            current = unit
        else:
            current += unit
    if current:
        bubbles.append(current)

    bubbles = [b for b in (b.strip() for b in bubbles) if b]
    if not bubbles:
        return [text]
    if len(bubbles) > max_bubbles:
        head = bubbles[: max_bubbles - 1]
        tail = "".join(bubbles[max_bubbles - 1 :])
        bubbles = [*head, tail]
    return bubbles


class Sender:
    def __init__(
        self,
        client: OneBotClient,
        settings: Settings,
        budget: DailyBudget,
        db: Any | None = None,
    ) -> None:
        self.client = client
        self.settings = settings
        self.budget = budget
        self.db = db
        self._delivery_status = ContextVar("delivery_status", default="")
        self._lock = asyncio.Lock()  # 同一时刻只发一个会话，避免气泡交错
        self.stats = {"sent": 0, "dropped": 0, "budgetBlocked": 0}

    # ------------------------------------------------------------------ public
    async def send_text(
        self,
        recipient: Recipient,
        text: str,
        *,
        typing: bool = True,
        reply_to: int | None = None,
        delay_mult: float = 1.0,
        delivered: list[str] | None = None,
        preflight: Callable[[], bool] | None = None,
    ) -> bool:
        text = sanitize_outgoing(text)
        if not text:
            return False

        bubbles = split_bubbles(text, max_bubbles=self.settings.max_bubbles)
        if not bubbles:
            return False

        async with self._lock:
            return await self._deliver(recipient, bubbles, typing=typing, reply_to=reply_to, delay_mult=delay_mult,
                                       delivered=delivered, preflight=preflight)

    async def send_bubbles(
        self,
        recipient: Recipient,
        bubbles: list[str],
        *,
        typing: bool = True,
        reply_to: int | None = None,
        delay_mult: float = 1.0,
        delivered: list[str] | None = None,
        max_bubbles: int | None = None,
        preflight: Callable[[], bool] | None = None,
    ) -> bool:
        """发送**已经分好段**的气泡。

        当模型自己给出了分段（`reply_bubbles`）时走这条路——她的节奏比
        服务端机械切句自然得多。清洗与数量上限仍然在这里兜底。
        """
        cleaned = [bubble for bubble in (sanitize_outgoing(item) for item in bubbles) if bubble]
        if not cleaned:
            return False
        limit = max(1, max_bubbles if max_bubbles is not None else self.settings.max_bubbles)
        if len(cleaned) > limit:
            head = cleaned[: limit - 1]
            cleaned = [*head, "".join(cleaned[limit - 1 :])]

        async with self._lock:
            return await self._deliver(
                recipient, cleaned, typing=typing, reply_to=reply_to, delivered=delivered, delay_mult=delay_mult,
                preflight=preflight,
            )

    async def send_segments(
        self,
        recipient: Recipient,
        segments: list[Segment],
        *,
        typing: bool = True,
    ) -> bool:
        """发送一段已经构造好的消息段（目前主要给表情包用）。

        **也要扣每日配额**：这是一条额外的 QQ 消息。早先它绕过 `_deliver`，
        于是「关掉表情包 / 每日上限」都拦不住它——配额是防风控的硬上限，
        从这条路出去的一条消息同样会被腾讯计数。
        """
        self._delivery_status.set("failed")
        if not segments:
            return False
        async with self._lock:
            if not self.budget.try_consume(1):
                self.stats["budgetBlocked"] += 1
                log.warning(
                    "今日发送配额已用尽，消息段被丢弃 -> %s", recipient.conversation_id
                )
                perspective().record(
                    "发送被配额拦截",
                    body=f"目标: {recipient.conversation_id}\n配额: {self.budget.stats()}",
                )
                return False
            return await self._deliver_segments(recipient, segments, typing=typing)

    # ----------------------------------------------------------------- internal
    async def _deliver(
        self,
        recipient: Recipient,
        bubbles: list[str],
        *,
        typing: bool,
        reply_to: int | None,
        delivered: list[str] | None = None,
        delay_mult: float = 1.0,
        preflight: Callable[[], bool] | None = None,
    ) -> bool:
        self._delivery_status.set("failed")
        pace = self.settings.typing
        if not self.budget.try_consume(len(bubbles)):
            self.stats["budgetBlocked"] += 1
            log.warning(
                "今日发送配额已用尽（%d 条），本条消息被丢弃 -> %s",
                self.settings.daily_send_limit,
                recipient.conversation_id,
            )
            perspective().record(
                "发送被配额拦截",
                body=f"目标: {recipient.conversation_id}\n配额: {self.budget.stats()}",
            )
            return False

        for index, bubble in enumerate(bubbles):
            if typing and index == 0:
                delay = self._typing_delay(bubble) * max(0.5, min(3.0, delay_mult))
                log.debug("打字延迟 %.0fms（%d 字）", delay, len(bubble))
                await asyncio.sleep(delay / 1000)
            elif index > 0:
                gap = jitter_ms(pace.bubble_gap_min_ms, pace.bubble_gap_max_ms)
                await asyncio.sleep(gap / 1000)

            if preflight is not None and not preflight():
                self._delivery_status.set("cancelled")
                return False

            segments: list[Segment] = []
            if reply_to is not None and index == 0:
                segments.append(Segment("reply", {"id": str(reply_to)}))
            segments.append(Segment("text", {"text": bubble}))

            if not await self._deliver_segments(recipient, segments, typing=False):
                return False
            if delivered is not None:
                delivered.append(bubble)

        return True

    async def send_voice(
        self, recipient: Recipient, audio: bytes, *, reply_to: int | None = None,
        preflight: Callable[[], bool] | None = None,
    ) -> bool:
        """发一条语音。音频先落临时文件，NapCat 负责转 silk；失败返回 False。"""
        self._delivery_status.set("failed")
        if not audio:
            return False
        directory = self.settings.data_dir / "tts"
        path = directory / f"voice-{uuid.uuid4().hex}.wav"
        try:
            try:
                directory.mkdir(parents=True, exist_ok=True)
                path.write_bytes(audio)
            except OSError as exc:
                log.warning("写语音文件失败: %s", exc)
                return False
            # NapCat 对相对路径会报「识别URL失败」；先给绝对路径，再退 file:// URI
            absolute = path.resolve()
            for spec in (str(absolute), absolute.as_uri()):
                if preflight and not preflight():
                    self._delivery_status.set("cancelled")
                    return False
                segments: list[Segment] = []
                if reply_to is not None:
                    segments.append(Segment("reply", {"id": str(reply_to)}))
                segments.append(Segment("record", {"file": spec}))
                if await self._deliver_segments(recipient, segments, typing=False):
                    return True
                if self.delivery_status == "unknown":
                    return False
            return False
        finally:
            with contextlib.suppress(OSError):
                path.unlink(missing_ok=True)

    async def _deliver_segments(self, recipient: Recipient, segments: list[Segment], *, typing: bool) -> bool:
        if recipient.is_group or (getattr(self, "permitted", None) and not self.permitted(recipient)):
            self._delivery_status.set("cancelled")
            return False
        payload = [seg.to_onebot() for seg in segments]
        action_id = uuid.uuid4().hex
        self._delivery_status.set("unknown")
        if self.db is not None:
            self.db.execute("INSERT INTO delivery_actions(id,conversation_id,created_at,status) VALUES(?,?,?,'unknown')",
                            (action_id, recipient.conversation_id, datetime.now().astimezone().isoformat()))
        try:
            mirror=getattr(self,"companion_channels",None)
            if mirror is not None:
                message_id=await mirror.deliver(action_id,recipient.user_id,payload)
            elif getattr(self.settings,"qq_channel_enabled",True):
                message_id = await self.client.send_private_msg(recipient.user_id, payload)
            else:
                from app.qq.client import OneBotNotConnected
                raise OneBotNotConnected("QQ 收发已关闭")
        except Exception as exc:
            from app.qq.client import OneBotError, OneBotNotConnected

            status = "failed" if isinstance(exc, OneBotError | OneBotNotConnected) else "unknown"
            self._delivery_status.set(status)
            if self.db is not None:
                self.db.execute("UPDATE delivery_actions SET status=?,error_type=? WHERE id=?",
                                (status, type(exc).__name__, action_id))
            self.stats["dropped"] += 1
            log.warning("发送失败 -> %s: %s", recipient.conversation_id, exc)
            perspective().record("发送失败", body=f"目标: {recipient.conversation_id}\n错误: {exc}")
            return False

        self._delivery_status.set("confirmed")
        if self.db is not None:
            self.db.execute("UPDATE delivery_actions SET status='confirmed',message_id=? WHERE id=?", (message_id, action_id))
        self.stats["sent"] += 1
        preview = "".join(str(s.data.get("text", "")) for s in segments if s.type == "text")[:100]
        receipt = mirror.receipt(action_id) if mirror is not None and hasattr(mirror, "receipt") else {"qq": "confirmed"}
        app_status = {"stored": "已保存", "unsupported": "不支持"}.get(receipt.get("app"), "未投递")
        qq_status = {"confirmed": "已确认", "failed": "失败", "queued": "待补发",
                     "unknown": "待核对"}.get(receipt.get("qq"), "未投递")
        log.info("→ [%s] QQ：%s · 伴侣：%s · %s", recipient.conversation_id, qq_status, app_status, preview or "[非文本]")
        return True

    @property
    def delivery_status(self) -> str:
        return self._delivery_status.get()

    def _typing_delay(self, text: str) -> float:
        # 总预算封顶：真实思考已经花掉的时间由调用方控制，这里只保证
        # 「拟真停顿」本身不会把一条回复推到一分钟以上。
        budget = max(1.0, float(getattr(self.settings, "max_reply_delay_ms", 60000)) / 1000.0)
        pace = self.settings.typing
        per_char = jitter_ms(pace.ms_per_char_min, pace.ms_per_char_max)
        raw = len(text) * per_char
        # 偶尔「想了一下才回」：10% 概率额外加一点
        if random.random() < 0.10:
            raw *= 1.5
        return min(budget, max(float(pace.delay_min_ms), min(float(pace.delay_max_ms), raw)))

    # ------------------------------------------------------------------- misc
    def snapshot(self) -> dict[str, object]:
        return {
            **self.stats,
            "budget": self.budget.stats(),
            "maxBubbles": self.settings.max_bubbles,
        }

    async def wait_until_quiet(self) -> None:
        """等待当前所有发送完成（关机时用）。"""
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(self._lock.acquire(), timeout=5.0)
            self._lock.release()
