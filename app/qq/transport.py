"""OneBot v11 传输层。

两种模式：
  forward —— 机器人主动连 NapCat 的 WS 服务。适合「机器人跑在本机」。
  reverse —— NapCat 反连机器人。适合「机器人部署在公网/服务器，
             家里电脑上的 NapCat 主动连过去」，不用开放入站端口给 QQ 端。

传输层只负责「把 JSON 送出去 / 收进来」，事件分发与请求应答匹配在上层
`client.py` 里做，这样两种模式共享同一套逻辑。
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import random
from abc import ABC, abstractmethod
from collections.abc import Callable
from typing import Any

from app.core.logging import get_logger

log = get_logger("qq.transport")

RawHandler = Callable[[dict[str, Any]], None]
ConnHandler = Callable[[bool], None]

_MAX_BACKOFF = 30.0
_MIN_BACKOFF = 1.0


class OneBotNotConnected(RuntimeError):
    """当前没有可用连接。调用方应决定是重试还是丢弃。"""


class Transport(ABC):
    name: str = "transport"

    def __init__(self) -> None:
        self._on_raw: RawHandler | None = None
        self._on_conn: ConnHandler | None = None
        self._connected = False

    @property
    def connected(self) -> bool:
        return self._connected

    def bind(self, on_raw: RawHandler, on_conn: ConnHandler) -> None:
        self._on_raw = on_raw
        self._on_conn = on_conn

    def _set_connected(self, value: bool) -> None:
        if self._connected == value:
            return
        self._connected = value
        log.info("%s 连接状态: %s", self.name, "已连接" if value else "已断开")
        if self._on_conn is not None:
            with contextlib.suppress(Exception):
                self._on_conn(value)

    def _emit_raw(self, payload: dict[str, Any]) -> None:
        if self._on_raw is not None:
            with contextlib.suppress(Exception):
                self._on_raw(payload)

    @abstractmethod
    async def start(self) -> None: ...

    @abstractmethod
    async def stop(self) -> None: ...

    @abstractmethod
    async def send_raw(self, payload: dict[str, Any]) -> None: ...


# --------------------------------------------------------------------- forward


class ForwardTransport(Transport):
    """机器人主动连接到 OneBot 实现端的 WS 服务。"""

    name = "forward"

    def __init__(self, url: str, access_token: str = "") -> None:
        super().__init__()
        self.url = url
        self.access_token = access_token
        self._task: asyncio.Task[None] | None = None
        self._ws: Any = None
        self._stop = asyncio.Event()

    async def start(self) -> None:
        if self._task is None or self._task.done():
            self._stop.clear()
            self._task = asyncio.create_task(self._run_forever(), name="onebot-forward")

    async def stop(self) -> None:
        self._stop.set()
        if self._ws is not None:
            with contextlib.suppress(Exception):
                await self._ws.close()
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None
        self._set_connected(False)

    async def send_raw(self, payload: dict[str, Any]) -> None:
        ws = self._ws
        if ws is None or not self._connected:
            raise OneBotNotConnected("forward 传输未连接")
        await ws.send(json.dumps(payload, ensure_ascii=False))

    async def _run_forever(self) -> None:
        from websockets.asyncio.client import connect

        headers = {"Authorization": f"Bearer {self.access_token}"} if self.access_token else None
        backoff = _MIN_BACKOFF

        while not self._stop.is_set():
            try:
                async with connect(
                    self.url,
                    additional_headers=headers,
                    ping_interval=20,
                    ping_timeout=20,
                    max_size=None,
                    open_timeout=10,
                ) as ws:
                    self._ws = ws
                    backoff = _MIN_BACKOFF
                    self._set_connected(True)
                    async for raw in ws:
                        self._handle_text(raw)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # 网络问题一律重连，不区分类型
                log.warning("连接 %s 失败: %s", self.url, exc)
            finally:
                self._ws = None
                self._set_connected(False)

            if self._stop.is_set():
                break
            delay = min(_MAX_BACKOFF, backoff) * (0.7 + random.random() * 0.6)
            log.info("%.1fs 后重连", delay)
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self._stop.wait(), timeout=delay)
            backoff = min(_MAX_BACKOFF, backoff * 2)

    def _handle_text(self, raw: str | bytes) -> None:
        try:
            payload = json.loads(raw)
        except (ValueError, TypeError):
            log.warning("收到无法解析的报文: %r", str(raw)[:200])
            return
        if isinstance(payload, dict):
            self._emit_raw(payload)


# --------------------------------------------------------------------- reverse


class ReverseTransport(Transport):
    """等 OneBot 实现端连进来。

    FastAPI 的 WebSocket 路由拿到连接后调用 `attach()`；之后再调 `detach()`。
    每次只有一条活跃连接——对单人机器人来说这足够了。
    """

    name = "reverse"

    def __init__(self, token: str = "") -> None:
        super().__init__()
        self.token = token
        self._ws: Any = None
        self._pump: asyncio.Task[None] | None = None
        self._stopped = False

    async def start(self) -> None:
        self._stopped = False
        log.info("reverse 模式：等待 OneBot 实现端连接")

    async def stop(self) -> None:
        self._stopped = True
        await self.detach()

    async def send_raw(self, payload: dict[str, Any]) -> None:
        ws = self._ws
        if ws is None or not self._connected:
            raise OneBotNotConnected("reverse 传输当前没有客户端连接")
        await ws.send_text(json.dumps(payload, ensure_ascii=False))

    def authorize(self, token: str | None, *, origin: str | None = None) -> bool:
        """校验反向连接携带的 access_token。

        **没配 token 时也要挡住浏览器**：浏览器发起的 WebSocket **不受**同源策略限制，
        所以本机任意网页都能连 `ws://127.0.0.1:8080/ws/onebot` 并伪造白名单里的 QQ 号
        （包括你自己）——空 token + 不校验来源，等于白名单形同虚设。
        NapCat 这类真正的适配器不会带 `Origin`，所以「带 Origin 一律拒绝」既安全又不误伤；
        真要跨源连，就得配 token。
        """
        provided = (token or "").replace("Bearer ", "").strip()
        if not self.token:
            if origin:
                log.warning("拒绝带 Origin 的反向连接（%s）：没有配置 reverse token", origin)
                return False
            return True
        return provided == self.token

    async def attach(self, ws: Any) -> None:
        await self.detach()
        self._ws = ws
        self._set_connected(True)
        self._pump = asyncio.create_task(self._pump_loop(ws), name="onebot-reverse")

    async def detach(self, ws: Any | None = None) -> None:
        """断开当前连接。

        `ws` 用来确认「断的是不是这一条」：重连时旧连接的处理协程可能晚一步才走到
        finally，那时 `_ws` 已经被新连接换掉了。不加判断就会把刚连上的新连接掐掉，
        表现为界面「已连接 → 立刻断开」来回抖。
        """
        if ws is not None and self._ws is not ws:
            return
        if self._pump is not None:
            self._pump.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._pump
            self._pump = None
        self._ws = None
        self._set_connected(False)

    async def wait_detached(self) -> None:
        """等这条反向连接结束。

        **读 socket 的只能有 `_pump_loop` 一个协程。** WebSocket 路由必须调这个方法，
        而不是自己去 `receive_text()`：两个协程并发读同一个 socket 违反 ASGI 规范，
        uvicorn 会直接报错断连——这正是 reverse 模式「连上就掉」的原因，
        而 forward 模式的测试永远覆盖不到它。
        """
        pump = self._pump
        if pump is None:
            return
        with contextlib.suppress(asyncio.CancelledError, Exception):
            # 用 wait 而不是 await：不传播 pump 的异常，也不取消它
            await asyncio.wait({pump})

    async def _pump_loop(self, ws: Any) -> None:
        try:
            while True:
                raw = await ws.receive_text()
                try:
                    payload = json.loads(raw)
                except (ValueError, TypeError):
                    log.warning("收到无法解析的报文: %r", str(raw)[:200])
                    continue
                if isinstance(payload, dict):
                    self._emit_raw(payload)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.info("反向连接结束: %s", exc)
        finally:
            if self._ws is ws:
                self._ws = None
                self._set_connected(False)
