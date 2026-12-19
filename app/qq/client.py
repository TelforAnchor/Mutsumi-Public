"""OneBot v11 客户端门面。

职责：
  · 持有传输层，把「原始报文」变成「事件」或「API 应答」
  · API 调用带超时与有限重试
  · 连接状态、心跳、登录信息等运行指标
上层（gateway / sender）只用这里暴露的方法。
"""

from __future__ import annotations

import asyncio
import contextlib
import time
import uuid
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from app.core.logging import get_logger
from app.qq.transport import (
    ForwardTransport,
    OneBotNotConnected,
    ReverseTransport,
    Transport,
)

log = get_logger("qq.client")

EventHandler = Callable[[dict[str, Any]], Awaitable[None] | None]

_DEFAULT_TIMEOUT = 15.0
_CALL_RETRIES = 2


class OneBotError(RuntimeError):
    def __init__(self, action: str, retcode: int, message: str) -> None:
        super().__init__(f"OneBot 调用 {action} 失败 (retcode={retcode}): {message}")
        self.action = action
        self.retcode = retcode


class OneBotDeliveryUncertain(RuntimeError):
    """OneBot may have accepted a send whose confirmation was lost."""


class OneBotClient:
    def __init__(
        self,
        *,
        mode: str,
        ws_url: str = "",
        access_token: str = "",
        reverse_token: str = "",
    ) -> None:
        self.mode = mode
        if mode == "reverse":
            self.transport: Transport = ReverseTransport(reverse_token)
        else:
            self.transport = ForwardTransport(ws_url, access_token)

        self._pending: dict[str, asyncio.Future[dict[str, Any]]] = {}
        self._handlers: dict[str, list[EventHandler]] = {}
        self._bootstrap: asyncio.Task[None] | None = None
        self._started_at = time.time()
        self._event_tasks: set[asyncio.Task[None]] = set()
        self.self_id: int = 0
        self.last_event_at: float = 0.0
        self.last_heartbeat_at: float = 0.0
        self.event_counts: dict[str, int] = {}

        self.transport.bind(self._on_raw, self._on_connection)

    # -------------------------------------------------------------- lifecycle
    async def start(self) -> None:
        await self.transport.start()
        # 连上之后主动拉一次登录信息，便于日志与后台展示。
        # **必须留住这个任务的引用**：`create_task` 的返回值没人拿的话，任务可能
        # 被 GC 掉，关停时也不会被取消——退出会打出「Task was destroyed but it
        # is pending」，把真正的错误淹掉。
        self._bootstrap = asyncio.create_task(self._bootstrap_identity(), name="onebot-bootstrap")

    async def stop(self) -> None:
        if self._bootstrap is not None:
            self._bootstrap.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._bootstrap
            self._bootstrap = None
        for future in self._pending.values():
            if not future.done():
                future.cancel()
        self._pending.clear()
        await self.transport.stop()
        await self.drain_events(timeout=5)

    async def _bootstrap_identity(self) -> None:
        """尽力而为地拉一次登录信息。

        没连上是**正常情况**（NapCat 还没起来），不是故障——所以安静退出。
        以前这里会把 `OneBotNotConnected` 抛到任务外面，日志里于是每次都多一段
        「future: <Task finished ... exception=OneBotNotConnected('未连接')>」，
        看着像出了事，其实只是没人在线。
        """
        try:
            for _ in range(30):
                if self.transport.connected:
                    break
                await asyncio.sleep(1.0)
            else:
                return

            info = await self.call("get_login_info", {}, timeout=8.0)
            if info:
                with contextlib.suppress(TypeError, ValueError):
                    self.self_id = int(info.get("user_id", 0) or 0)
                log.info("已登录 QQ: %s (%s)", info.get("nickname"), self.self_id)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.debug("拉取登录信息失败（不影响运行）: %s", exc)

    @property
    def connected(self) -> bool:
        return self.transport.connected

    # --------------------------------------------------------------- handlers
    def on(self, post_type: str, handler: EventHandler) -> None:
        self._handlers.setdefault(post_type, []).append(handler)

    def _on_connection(self, connected: bool) -> None:
        if not connected:
            for future in self._pending.values():
                if not future.done():
                    future.set_exception(OneBotNotConnected("连接已断开"))
            self._pending.clear()

    def _on_raw(self, payload: dict[str, Any]) -> None:
        echo = payload.get("echo")
        if echo is not None and ("status" in payload or "retcode" in payload):
            future = self._pending.pop(str(echo), None)
            if future is not None and not future.done():
                future.set_result(payload)
            return

        self.last_event_at = time.time()
        post_type = str(payload.get("post_type", "unknown"))
        self.event_counts[post_type] = self.event_counts.get(post_type, 0) + 1
        if post_type == "meta_event":
            self.last_heartbeat_at = time.time()
            if payload.get("meta_event_type") == "heartbeat":
                self_id = payload.get("self_id")
                if self_id:
                    self.self_id = int(self_id)

        for handler in self._handlers.get(post_type, ()):
            self._spawn(handler, payload)

    def _spawn(self, handler: EventHandler, payload: dict[str, Any]) -> None:
        async def runner() -> None:
            try:
                result = handler(payload)
                if asyncio.iscoroutine(result):
                    await result
            except Exception:
                log.exception("事件处理失败 post_type=%s", payload.get("post_type"))

        task = asyncio.create_task(runner(), name=f"event-{payload.get('post_type')}")
        self._event_tasks.add(task)
        task.add_done_callback(self._event_tasks.discard)

    async def drain_events(self, *, timeout: float = 30.0) -> None:
        tasks = set(self._event_tasks)
        if not tasks:
            return
        _, pending = await asyncio.wait(tasks, timeout=timeout)
        for task in pending:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    # ------------------------------------------------------------- api calling
    async def call(
        self,
        action: str,
        params: dict[str, Any] | None = None,
        *,
        timeout: float = _DEFAULT_TIMEOUT,
        retries: int = _CALL_RETRIES,
    ) -> dict[str, Any]:
        """调用 OneBot API。返回 data 字段（可能为空 dict）。

        连接未就绪或调用失败时抛异常；调用方决定重试策略。
        """
        last_error: Exception | None = None
        for attempt in range(retries + 1):
            if not self.transport.connected:
                last_error = OneBotNotConnected("未连接")
                if attempt < retries:
                    await asyncio.sleep(0.8 * (attempt + 1))
                    continue
                raise last_error

            echo = uuid.uuid4().hex
            loop = asyncio.get_running_loop()
            future: asyncio.Future[dict[str, Any]] = loop.create_future()
            self._pending[echo] = future
            submitted = False
            try:
                await self.transport.send_raw({"action": action, "params": params or {}, "echo": echo})
                submitted = True
                response = await asyncio.wait_for(future, timeout=timeout)
            except TimeoutError as exc:
                last_error = exc
                log.warning("调用 %s 超时 (attempt %d)", action, attempt + 1)
                continue
            except OneBotNotConnected as exc:
                if submitted and action == "send_private_msg":
                    raise OneBotDeliveryUncertain("QQ 发送后连接断开，未收到回执") from exc
                last_error = exc
                if attempt < retries:
                    await asyncio.sleep(0.8 * (attempt + 1))
                    continue
                raise
            finally:
                self._pending.pop(echo, None)

            retcode = int(response.get("retcode", 0) or 0)
            if retcode != 0:
                message = str(response.get("message") or response.get("wording") or "")
                raise OneBotError(action, retcode, message)
            data = response.get("data")
            return data if isinstance(data, dict) else {}

        raise last_error if last_error else RuntimeError(f"{action} 调用失败")

    # ------------------------------------------------------------ convenience
    async def set_input_status(self, user_id: int, typing: bool) -> bool:
        """私聊「对方正在输入」提示（NapCat 扩展 action，仅 C2C）。

        失败一律吞掉：这只是体验细节，绝不能影响发消息。
        """
        try:
            await self.call(
                "set_input_status",
                {"user_id": str(user_id), "event_type": 1 if typing else 0},
                timeout=5.0,
                retries=0,
            )
            return True
        except Exception:  # noqa: BLE001
            return False

    async def send_private_msg(self, user_id: int, message: list[dict[str, Any]]) -> int:
        # **发消息不重试**：超时只说明「没收到回执」，不代表没发出去。
        # 重试会在 NapCat 已经发出、只是应答丢了的情况下再发一遍——
        # 用户会收到两三条一模一样的话。只读接口（get_*）重试是安全的，这里不是。
        data = await self.call(
            "send_private_msg", {"user_id": user_id, "message": message}, retries=0
        )
        try:
            message_id = int(data.get("message_id", 0) or 0)
        except (TypeError, ValueError) as exc:
            raise OneBotDeliveryUncertain("QQ 返回了无效的消息编号") from exc
        if not message_id:
            raise OneBotDeliveryUncertain("QQ 回执未提供消息编号")
        return message_id

    async def send_group_msg(self, group_id: int, message: list[dict[str, Any]]) -> int:
        data = await self.call(
            "send_group_msg", {"group_id": group_id, "message": message}, retries=0
        )
        with contextlib.suppress(TypeError, ValueError):
            return int(data.get("message_id", 0) or 0)
        return 0

    async def get_image(self, file: str) -> str:
        """把图片段里的 file 换成可下载的本地路径或 URL。"""
        data = await self.call("get_image", {"file": file}, timeout=10.0, retries=0)
        local = str(data.get("file") or "")
        # 同机 NapCat 优先走本地缓存；远程部署不能读它的磁盘，改用返回的 URL。
        if local and Path(local).is_file():
            return local
        return str(data.get("url") or local)

    async def get_msg(self, message_id: int) -> dict[str, Any]:
        return await self.call("get_msg", {"message_id": message_id})

    async def can_send_image(self) -> bool:
        try:
            data = await self.call("can_send_image", {}, timeout=6.0, retries=0)
        except Exception:
            return False
        return bool(data.get("yes"))

    # ------------------------------------------------------------------ status
    def stats(self) -> dict[str, Any]:
        now = time.time()
        return {
            "mode": self.mode,
            "connected": self.connected,
            "selfId": self.self_id,
            "uptimeSeconds": int(now - self._started_at),
            "secondsSinceLastEvent": int(now - self.last_event_at) if self.last_event_at else None,
            "secondsSinceHeartbeat": int(now - self.last_heartbeat_at) if self.last_heartbeat_at else None,
            "pendingCalls": len(self._pending),
            "eventCounts": dict(self.event_counts),
        }
