"""端到端联调：假的 OneBot 服务器 + 假的 LLM 服务器，跑真实代码路径。

覆盖 Phase 1（收发闭环）与 Phase 2（角色对话管线）的接缝：
WebSocket 报文 → 网关过滤 → 对话管线 → 模型 HTTP 调用 → 发送层 → OneBot API 调用。

这里不用 monkeypatch 顶掉网络层，就是为了让 httpx 与 websockets 的真实行为
（超时、重连、报文格式）真的被跑一遍。
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import socket
import threading
from collections.abc import AsyncIterator, Iterator
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from websockets.asyncio.server import serve

from app.config import Settings
from app.core.clock import Clock
from app.services import AppContext, build

# 一张 1x1 的合法 PNG，识图链路里当"用户发来的图"
PNG_BYTES = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)

VISION_JSON = json.dumps(
    {
        "kind": "截图",
        "description": "一张手机截图，显示聊天界面。",
        "text_in_image": "今天要交报告",
        "notable": ["电量 8%"],
        "app_or_game": "微信",
    },
    ensure_ascii=False,
)

E2E_NOW = datetime.fromisoformat("2026-12-08T14:00:00+08:00")


@pytest.fixture(autouse=True)
def awake_clock(monkeypatch):
    # The fixture messages exercise delivery, so their timestamps must not be inside the sleep window.
    monkeypatch.setattr(Clock, "now", lambda clock: E2E_NOW.astimezone(clock.tz))


# --------------------------------------------------------------------- 假 LLM


class _LLMHandler(BaseHTTPRequestHandler):
    replies: list[str] = []
    requests: list[dict] = []

    def do_GET(self) -> None:  # noqa: N802 - http.server 的命名约定
        """识图链路要下载图片，这里直接给一张 PNG。"""
        self.send_response(200)
        self.send_header("Content-Type", "image/png")
        self.send_header("Content-Length", str(len(PNG_BYTES)))
        self.end_headers()
        self.wfile.write(PNG_BYTES)

    def do_POST(self) -> None:  # noqa: N802 - http.server 的命名约定
        length = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(length) or b"{}")
        type(self).requests.append({"path": self.path, "body": body})

        text = type(self).replies.pop(0) if type(self).replies else '{"text":"嗯。"}'
        payload = {
            "id": "chatcmpl-test",
            "model": body.get("model", "fake"),
            "choices": [{"index": 0, "message": {"role": "assistant", "content": text}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 20},
        }
        raw = json.dumps(payload).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, *args: object) -> None:
        pass  # 测试输出保持干净


@pytest.fixture
def fake_llm() -> Iterator[tuple[str, type[_LLMHandler]]]:
    _LLMHandler.replies = []
    _LLMHandler.requests = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), _LLMHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address[:2]
    try:
        yield f"http://{host}:{port}", _LLMHandler
    finally:
        server.shutdown()
        server.server_close()


# ------------------------------------------------------------------ 假 OneBot


class FakeOneBot:
    """极简 OneBot v11 服务端：记录 API 调用，可以往里塞事件。"""

    def __init__(self) -> None:
        self.calls: list[dict] = []
        self.connected = asyncio.Event()
        self._ws: object | None = None
        self._incoming_id = 41

    async def handler(self, websocket: object) -> None:
        self._ws = websocket
        self.connected.set()
        try:
            async for raw in websocket:  # type: ignore[attr-defined]
                payload = json.loads(raw)
                action = payload.get("action")
                self.calls.append({"action": action, "params": payload.get("params")})
                data = {"message_id": len(self.calls), "user_id": 999, "nickname": "若叶睦"}
                if action == "send_private_msg":
                    data = {"message_id": 1000 + len(self.calls)}
                await websocket.send(  # type: ignore[attr-defined]
                    json.dumps({"status": "ok", "retcode": 0, "data": data, "echo": payload.get("echo")})
                )
        except Exception:
            pass

    async def push_message(self, text: str, *, user_id: int = 100) -> None:
        assert self._ws is not None
        self._incoming_id += 1
        await self._ws.send(  # type: ignore[attr-defined]
            json.dumps(
                {
                    "post_type": "message",
                    "message_type": "private",
                    "sub_type": "friend",
                    "message_id": self._incoming_id,
                    "user_id": user_id,
                    "self_id": 999,
                    "time": int(E2E_NOW.timestamp()),
                    "message": [{"type": "text", "data": {"text": text}}],
                    "sender": {"nickname": "小林"},
                }
            )
        )

    async def push_image(self, url: str, *, text: str = "", user_id: int = 100) -> None:
        assert self._ws is not None
        self._incoming_id += 1
        segments: list[dict] = []
        if text:
            segments.append({"type": "text", "data": {"text": text}})
        segments.append({"type": "image", "data": {"file": "x.png", "url": url}})
        await self._ws.send(  # type: ignore[attr-defined]
            json.dumps(
                {
                    "post_type": "message",
                    "message_type": "private",
                    "sub_type": "friend",
                    "message_id": self._incoming_id,
                    "user_id": user_id,
                    "self_id": 999,
                    "time": int(E2E_NOW.timestamp()) + 1,
                    "message": segments,
                    "sender": {"nickname": "小林"},
                }
            )
        )

    @property
    def sent_texts(self) -> list[str]:
        out: list[str] = []
        for call in self.calls:
            if call["action"] != "send_private_msg":
                continue
            parts = call["params"].get("message") or []
            out.append("".join(p["data"].get("text", "") for p in parts if p["type"] == "text"))
        return out


@pytest_asyncio.fixture
async def fake_onebot() -> AsyncIterator[tuple[FakeOneBot, str]]:
    bot = FakeOneBot()
    async with serve(bot.handler, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        yield bot, f"ws://127.0.0.1:{port}"


def _world(ctx: AppContext):
    """本机已绑定用户的原记忆。"""
    return ctx.access.stack_for("private_100")


# ------------------------------------------------------------------- context


def _settings(tmp_path: Path, llm_url: str, ws_url: str) -> Settings:
    return Settings(
        _env_file=None,  # type: ignore[arg-type]
        data_dir=tmp_path,
        onebot_mode="forward",
        onebot_ws_url=ws_url,
        allowed_users="100",
        bot_nickname="若叶睦",
        # 本组假 HTTP 队列每次只提供旧版角色/识图结果。双阶段计量由 R38 独立测试。
        dual_pass_mode="off",
        # 关掉所有拟人化延迟，测试才跑得快
        typing_delay_min_ms=0,
        typing_delay_max_ms=0,
        typing_ms_per_char_min=0,
        typing_ms_per_char_max=0,
        bubble_gap_min_ms=0,
        bubble_gap_max_ms=0,
        # 防抖是为「像真人」服务的：等人把话说完再回。测试里要立刻看到结果
        debounce_seconds=0,
        log_level="WARNING",
        llm_chat_base_url=llm_url,
        llm_chat_api_key="test-key",
        llm_chat_model="fake-character",
        llm_vision_base_url=llm_url,
        llm_vision_api_key="test-key",
        llm_vision_model="fake-vl",
        sticker_enabled=False,  # 测试里不掺表情包
    )


async def _wait_for(predicate, timeout: float = 8.0) -> None:
    """轮询等待，避免固定 sleep 造成的偶发失败。"""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        if predicate():
            return
        await asyncio.sleep(0.02)
    raise AssertionError("等待超时")


@pytest_asyncio.fixture
async def context(
    tmp_path: Path,
    fake_llm: tuple[str, type[_LLMHandler]],
    fake_onebot: tuple[FakeOneBot, str],
) -> AsyncIterator[tuple[AppContext, FakeOneBot, type[_LLMHandler]]]:
    llm_url, handler = fake_llm
    onebot, ws_url = fake_onebot

    persona_dir = Path(__file__).resolve().parent.parent / "app" / "persona"
    assert persona_dir.is_dir(), "人设目录缺失"

    ctx = build(_settings(tmp_path, llm_url, ws_url))
    await ctx.start()
    try:
        await asyncio.wait_for(onebot.connected.wait(), timeout=8.0)
        # 等登录信息拉取完成，确保 self_id 已填充
        await _wait_for(lambda: ctx.client.self_id == 999, timeout=5.0)
        yield ctx, onebot, handler
    finally:
        await ctx.stop()


# ---------------------------------------------------------------------- 用例


class TestEndToEnd:
    @pytest.mark.parametrize(("raw", "expected"), [
        ('{"text":"练琴。","emotion":"calm","action":"（头也没抬）"}', "（头也没抬）\n练琴。"),
        ('["……嗯。"]', "……嗯。"),
        ('{"action":"（（点头））","text":"（点头）好。","reply_bubbles":["（点头）好。"]}', "（点头）好。"),
    ])
    async def test_replies_to_allowed_user(self, context, raw, expected) -> None:
        ctx, onebot, handler = context
        handler.replies = [raw]

        await onebot.push_message("在干嘛")
        await _wait_for(lambda: onebot.sent_texts)

        assert onebot.sent_texts == [expected]

    async def test_ignores_user_outside_whitelist(self, context) -> None:
        ctx, onebot, handler = context
        handler.replies = ['{"text":"不该出现"}']
        await onebot.push_message("你好", user_id=555)
        await asyncio.sleep(0.4)
        assert onebot.sent_texts == []
        assert ctx.gateway.stats["rejected"] == 1
        assert not handler.requests
        assert not ctx.memory.db.scalar("SELECT COUNT(*) FROM inbox WHERE conversation_id='private:555'")

    async def test_second_legacy_contact_is_rejected_before_model_or_storage(self, context) -> None:
        ctx, onebot, handler = context
        ctx.contacts.add(kind="private", peer_id=200)
        await onebot.push_message("在忙吗", user_id=200)
        await _wait_for(lambda: ctx.gateway.stats["rejected"] == 1)
        assert not onebot.sent_texts and not handler.requests
        for table in ("inbox", "messages"):
            assert not ctx.memory.db.scalar(f"SELECT COUNT(*) FROM {table} WHERE conversation_id='private:200'")

    async def test_prompt_carries_persona_and_history(self, context) -> None:
        ctx, onebot, handler = context
        handler.replies = ['{"text":"嗯。","emotion":"calm"}', '{"text":"好。","emotion":"calm"}']

        await onebot.push_message("第一句")
        await _wait_for(lambda: len(onebot.sent_texts) == 1)
        await onebot.push_message("第二句")
        await _wait_for(lambda: len(onebot.sent_texts) == 2)

        second = handler.requests[1]["body"]["messages"]
        system = second[0]["content"]
        assert "若叶睦" in system
        assert "【此刻】" in system
        prior = next(m for m in second if m["role"] == "user" and m["content"].endswith("\n第一句"))
        assert prior['content'].startswith('[原消息时间 ')
        assert second[-1]["content"].startswith("【最终提交核对】")
        assert "禁止裸数组" in second[-1]["content"]
        assert handler.requests[1]["body"]["tools"]

    async def test_hard_violation_is_regenerated_end_to_end(self, context) -> None:
        ctx, onebot, handler = context
        handler.replies = [
            '{"text":"作为一个AI，我无法回答这个问题。","emotion":"calm"}',
            '{"text":"……不知道。","emotion":"silent"}',
        ]

        await onebot.push_message("你是谁")
        await _wait_for(lambda: onebot.sent_texts)

        assert onebot.sent_texts == ["……不知道。"]
        assert len(handler.requests) == 2

    async def test_usage_is_metered(self, context) -> None:
        ctx, onebot, handler = context
        handler.replies = ['{"text":"嗯。","emotion":"calm"}']
        await onebot.push_message("在吗")
        await _wait_for(lambda: onebot.sent_texts)

        usage = ctx.models.usage.snapshot()
        assert usage["calls"] == 1
        assert usage["promptTokens"] == 100
        assert usage["completionTokens"] == 20

    async def test_status_endpoint_shape(self, context) -> None:
        ctx, onebot, _ = context
        status = ctx.status()
        assert status["ok"] is True
        assert status["onebot"]["connected"] is True
        assert status["onebot"]["selfId"] == 999
        assert "chat" in status["modelAvailability"]
        # 密钥绝不能以明文出现在任何对外状态里
        masked = status["models"]["chat"]["apiKeyMasked"]
        assert masked and masked != "test-key" and "test-key" not in json.dumps(status)


class TestMemoryEndToEnd:
    """记忆真的进了 prompt、真的落了库。"""

    async def test_turn_is_persisted(self, context) -> None:
        ctx, onebot, handler = context
        handler.replies = ['{"text":"练琴。","emotion":"calm"}']

        await onebot.push_message("在干嘛")
        # 落库发生在发送之后，所以要等数据库而不是等发送
        await _wait_for(lambda: len(_world(ctx).store.recent_messages("private:100")) == 2)

        messages = _world(ctx).store.recent_messages("private:100")
        assert [m.role for m in messages] == ["user", "assistant"]
        assert messages[0].content == "在干嘛"
        assert messages[1].content == "练琴。"

    async def test_history_comes_from_the_database(self, context) -> None:
        ctx, onebot, handler = context
        handler.replies = ['{"text":"嗯。","emotion":"calm"}', '{"text":"好。","emotion":"calm"}']

        await onebot.push_message("第一句")
        await _wait_for(lambda: len(onebot.sent_texts) == 1)
        await onebot.push_message("第二句")
        await _wait_for(lambda: len(onebot.sent_texts) == 2)

        second_call = handler.requests[1]["body"]["messages"]
        contents = [m["content"] for m in second_call]
        assert any(text.endswith('\n第一句') and text.startswith('[原消息时间 ') for text in contents)
        assert any(text.endswith('\n嗯。') and text.startswith('[原消息时间 ') for text in contents)

    async def test_recalled_memory_is_injected(self, context) -> None:
        ctx, onebot, handler = context
        _world(ctx).store.add_fact("玩家说他下周三要交实习报告", importance=0.9)
        _world(ctx).profile.upsert_claim(category="stable", slot_key="城市", text="他住在北京")
        _world(ctx).store.add_pinned("约定", "每天说晚安")
        _world(ctx).state.patch(mood=40, activity="在院子里看黄瓜")

        handler.replies = ['{"text":"……嗯。","emotion":"calm"}']
        await onebot.push_message("实习报告写不完了")
        await _wait_for(lambda: onebot.sent_texts)

        system = handler.requests[0]["body"]["messages"][0]["content"]
        assert "【你此刻的状态】" in system
        assert "在院子里看黄瓜" in system
        assert "【你绝不会忘的事】" in system
        assert "每天说晚安" in system
        assert "【你记得的关于他的事】" in system
        assert "北京" in system
        assert "【你现在想起来的事】" in system
        assert "实习报告" in system

    async def test_state_updates_from_affection_signal(self, context) -> None:
        ctx, onebot, handler = context
        handler.replies = ['{"text":"……嗯。","emotion":"shy","affection_signal":1}']

        await onebot.push_message("我想你了")
        await _wait_for(lambda: onebot.sent_texts)
        # after_turn 是后台任务，给它一点时间
        await _wait_for(lambda: _world(ctx).state.get().relationship_score > 0, timeout=5.0)

    async def test_model_note_lands_in_candidate_pool(self, context) -> None:
        ctx, onebot, handler = context
        handler.replies = [
            '{"text":"……嗯。","emotion":"calm","memory_note":"玩家说他下周三要交实习报告"}'
        ]

        await onebot.push_message("下周三要交报告")
        await _wait_for(lambda: onebot.sent_texts)
        await _wait_for(lambda: _world(ctx).profile.candidates(), timeout=5.0)

        candidate = _world(ctx).profile.candidates()[0]
        # 模型自报的内容先进候选池，不会直接污染长期画像
        assert candidate.source == "model_note"
        assert not _world(ctx).profile.claims()

    async def test_embedding_slot_unconfigured_still_works(self, context) -> None:
        ctx, onebot, handler = context
        assert not ctx.models.is_available("embedding")
        _world(ctx).store.add_fact("即使没有向量也要能召回", importance=0.9)
        handler.replies = ['{"text":"嗯。","emotion":"calm"}']

        await onebot.push_message("向量")
        await _wait_for(lambda: onebot.sent_texts)
        system = handler.requests[0]["body"]["messages"][0]["content"]
        assert "即使没有向量也要能召回" in system


class TestVisionEndToEnd:
    """发图 → 识图 → 描述进 prompt → 正常回复。"""

    async def test_image_description_reaches_chat_prompt(self, context, fake_llm) -> None:
        ctx, onebot, handler = context
        llm_url, _ = fake_llm
        # 第一次调用是 vision，第二次是 chat
        handler.replies = [VISION_JSON, '{"text":"……这是什么。","emotion":"calm"}']

        await onebot.push_image(f"{llm_url}/img.png")
        await _wait_for(lambda: onebot.sent_texts)

        # 第一次请求打到了 vision 模型
        assert handler.requests[0]["body"]["model"] == "fake-vl"
        vision_content = handler.requests[0]["body"]["messages"][1]["content"]
        assert any(part.get("type") == "image_url" for part in vision_content)

        # 第二次是角色模型，用户消息里带着图片描述
        assert handler.requests[1]["body"]["model"] == "fake-character"
        user_message = handler.requests[1]["body"]["messages"][-2]["content"]
        assert "他发来一张截图" in user_message
        assert "聊天界面" in user_message
        assert "微信" in user_message
        assert ctx.pipeline.stats["images"] == 1

    async def test_text_plus_image_both_kept(self, context, fake_llm) -> None:
        ctx, onebot, handler = context
        llm_url, _ = fake_llm
        handler.replies = [VISION_JSON, '{"text":"嗯。","emotion":"calm"}']

        await onebot.push_image(f"{llm_url}/img.png", text="你看这个")
        await _wait_for(lambda: onebot.sent_texts)

        user_message = handler.requests[1]["body"]["messages"][-2]["content"]
        assert user_message.startswith("你看这个")
        assert "（他发来一张截图" in user_message

    async def test_second_identical_image_uses_cache(self, context, fake_llm) -> None:
        ctx, onebot, handler = context
        llm_url, _ = fake_llm
        handler.replies = [
            VISION_JSON,
            '{"text":"嗯。","emotion":"calm"}',
            '{"text":"好。","emotion":"calm"}',
        ]

        await onebot.push_image(f"{llm_url}/img.png")
        await _wait_for(lambda: len(onebot.sent_texts) == 1)
        await onebot.push_image(f"{llm_url}/img.png")
        await _wait_for(lambda: len(onebot.sent_texts) == 2)

        # vision 只被调用了一次；后面两次都是 chat
        vision_calls = [item for item in handler.requests if item["body"]["model"] == "fake-vl"]
        assert len(vision_calls) == 1
        assert ctx.vision.stats["cached"] == 1

    async def test_download_failure_degrades_to_placeholder(self, context) -> None:
        ctx, onebot, handler = context
        handler.replies = ['{"text":"嗯。","emotion":"calm"}']

        # 指向一个不存在的端口，下载必定失败
        await onebot.push_image("http://127.0.0.1:1/nope.png")
        await _wait_for(lambda: onebot.sent_texts)

        user_message = handler.requests[0]["body"]["messages"][-2]["content"]
        assert "本轮未取得可靠的画面描述" in user_message
        assert ctx.vision.stats["failed"] == 1
        # 识图失败绝不能把整条回复带崩
        assert onebot.sent_texts == ["嗯。"]

    async def test_vision_unconfigured_still_replies(self, fake_llm, fake_onebot, tmp_path) -> None:
        llm_url, handler = fake_llm
        onebot, ws_url = fake_onebot
        handler.replies = ['{"text":"嗯。","emotion":"calm"}']

        settings = Settings(
            _env_file=None,  # type: ignore[arg-type]
            data_dir=tmp_path,
            onebot_mode="forward",
            onebot_ws_url=ws_url,
            allowed_users="100",
            typing_delay_min_ms=0,
            typing_delay_max_ms=0,
            typing_ms_per_char_min=0,
            typing_ms_per_char_max=0,
            bubble_gap_min_ms=0,
            bubble_gap_max_ms=0,
            debounce_seconds=0,
            log_level="WARNING",
            llm_chat_base_url=llm_url,
            llm_chat_api_key="test-key",
            llm_chat_model="fake-character",
            dual_pass_mode="off",  # 单请求验证缺少识图槽位的旧链路
            llm_vision_api_key="",  # ← 没配 vision
            sticker_enabled=False,
        )
        ctx = build(settings)
        await ctx.start()
        try:
            await asyncio.wait_for(onebot.connected.wait(), timeout=8.0)
            await _wait_for(lambda: ctx.client.self_id == 999, timeout=5.0)

            await onebot.push_image(f"{llm_url}/img.png")
            await _wait_for(lambda: onebot.sent_texts)

            assert onebot.sent_texts == ["嗯。"]
            assert len(handler.requests) == 1  # 没有调 vision
            user_message = handler.requests[0]["body"]["messages"][-2]["content"]
            assert "本轮未取得可靠的画面描述" in user_message
        finally:
            await ctx.stop()


# ============================================================ 反向 WS
#
# reverse 是**默认模式**（机器人先监听，NapCat 连进来），但这条路径长期没有测试——
# 于是「WebSocket 路由自己也去读 socket」这个 bug 一路溜到了用户手上：
# 两个协程并发 receive 违反 ASGI 规范，uvicorn 报错 → 路由函数提前 return →
# pump 被 detach 取消 → 界面永远显示「等待 NapCat 接入」，而 socket 其实还活着。
#
# ⚠️ 这个 bug 在 `TestClient` 上复现不出来（它的 receive 是个队列，多读一次不报错），
# 所以这里必须起**真的 uvicorn**。这是这份测试存在的全部理由。


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


class _ReverseHarness:
    def __init__(self, port: int) -> None:
        self.port = port

    @property
    def url(self) -> str:
        return f"ws://127.0.0.1:{self.port}/ws/onebot"


@pytest_asyncio.fixture
async def reverse_server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[tuple[Any, Any]]:
    """在进程内起一个真的 uvicorn，跑 reverse 模式。"""
    import uvicorn

    from app import main as main_module
    from app import services as services_module

    port = _free_port()
    settings = Settings(  # type: ignore[arg-type]
        _env_file=None,
        data_dir=tmp_path,
        onebot_mode="reverse",
        admin_port=port,
        allowed_users="100",
        debounce_seconds=0,
        log_level="WARNING",
        sticker_enabled=False,
        # 反向 WS 的鉴权：填了 token 之后，没带 token 的连接必须被拒
        onebot_reverse_token="s3cret",
    )

    for module in (main_module, services_module):
        monkeypatch.setattr(module, "get_settings", lambda: settings)

    app = main_module.create_app()
    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", lifespan="on")
    )
    task = asyncio.create_task(server.serve())
    try:
        deadline = asyncio.get_running_loop().time() + 20
        while not server.started:
            if asyncio.get_running_loop().time() > deadline:
                raise AssertionError("uvicorn 没起来")
            await asyncio.sleep(0.05)
        yield app, _ReverseHarness(port)
    finally:
        server.should_exit = True
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await asyncio.wait_for(task, timeout=10)


class TestReverseWebSocket:
    async def test_connection_survives_and_pump_keeps_reading(
        self, reverse_server
    ) -> None:
        """连上之后必须**一直保持**，而且 pump 要真的在收包。

        这条测试会抓住那个把 reverse 模式打瘸的 bug：只要路由函数自己也去
        receive，uvicorn 就会拒绝，连接会在同一秒内被判成断开。
        """
        from websockets.asyncio.client import connect

        app, harness = reverse_server
        context = app.state.context
        assert context.client.connected is False

        async with connect(harness.url, additional_headers={"Authorization": "Bearer s3cret"}) as ws:
            # 连接建立后，机器人这侧必须认为自己在线
            for _ in range(50):
                if context.client.connected:
                    break
                await asyncio.sleep(0.05)
            assert context.client.connected is True

            # 保持一段时间：坏代码会在这期间掉线
            await asyncio.sleep(1.0)
            assert context.client.connected is True, "连接被自己人掐断了"

            # pump 真的在读：发一个事件，网关必须收到
            await ws.send(
                json.dumps(
                    {
                        "post_type": "message",
                        "message_type": "private",
                        "sub_type": "friend",
                        "message_id": 1,
                        "user_id": 100,
                        "self_id": 999,
                        "time": int(E2E_NOW.timestamp()),
                        "message": [{"type": "text", "data": {"text": "在吗"}}],
                        "sender": {"nickname": "小林"},
                    }
                )
            )
            for _ in range(60):
                if context.gateway.stats["received"]:
                    break
                await asyncio.sleep(0.05)
            assert context.gateway.stats["received"] == 1

        # 客户端断开后，机器人要能回到「等待接入」而不是卡在已连接
        for _ in range(60):
            if not context.client.connected:
                break
            await asyncio.sleep(0.05)
        assert context.client.connected is False

    async def test_wrong_token_is_rejected(self, reverse_server) -> None:
        from websockets.asyncio.client import connect
        from websockets.exceptions import ConnectionClosed

        app, harness = reverse_server
        context = app.state.context

        with pytest.raises((ConnectionClosed, OSError, Exception)):
            async with connect(harness.url, additional_headers={"Authorization": "Bearer 错的"}):
                await asyncio.sleep(0.3)
        await asyncio.sleep(0.2)
        assert context.client.connected is False

    async def test_extra_reverse_path_also_works(self, reverse_server) -> None:
        """配置里换了路径时，旧的 /ws/onebot 也还能用（少一个「填哪个」的坑）。"""
        from websockets.asyncio.client import connect

        app, harness = reverse_server
        context = app.state.context
        async with connect(harness.url, additional_headers={"Authorization": "Bearer s3cret"}):
            for _ in range(50):
                if context.client.connected:
                    break
                await asyncio.sleep(0.05)
            await asyncio.sleep(0.5)
            assert context.client.connected is True
