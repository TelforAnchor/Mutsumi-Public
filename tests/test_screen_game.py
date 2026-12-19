from datetime import datetime
from io import BytesIO
from unittest.mock import AsyncMock, Mock

import pytest
from PIL import Image, ImageDraw

from app.config import Settings
from app.llm.client import ChatResult
from app.llm.protocol import parse_game_comment
from app.screen import invited_to_look
from app.services import build


def test_screen_invitation_is_specific_to_current_request():
    assert invited_to_look("睦，看看我的屏幕")
    assert invited_to_look("来看看我打游戏")
    assert invited_to_look("陪我工作", together=True)
    assert not invited_to_look("今天我打了游戏")
    assert not invited_to_look("不要看我的屏幕")
    assert not invited_to_look("明天给你看屏幕")


@pytest.mark.parametrize("raw", ['[[139]]', '{"text":"[[140]]"}', '{"text":[[140]]}',
                                  '{"text":"…"}', '{"text":"","action":"看向屏幕"}'])
def test_game_comment_suppresses_reference_and_silent_outputs(raw):
    assert parse_game_comment(raw) is None


def test_game_comment_reads_role_protocol_and_preserves_legacy_text():
    reply = parse_game_comment('{"reply_bubbles":["[[139]]","（抬起手）桥板掉下去了。"],"text":"","emotion":"surprised"}')
    assert reply.text == "桥板掉下去了。" and reply.emotion == "surprised"
    assert parse_game_comment('{"text":"她抓住桥沿了。"}').text == "她抓住桥沿了。"
    assert parse_game_comment('{"reply_bubbles":[],"text":"保留沉默。"}') is None
    assert parse_game_comment('{"reply_bubbles":["（抬头）"],"text":""}') is None


@pytest.mark.asyncio
async def test_game_screen_uses_fresh_frame_and_compact_context(tmp_path):
    ctx = build(Settings(_env_file=None, data_dir=tmp_path, allowed_users=[812345],
                         screen_watch_enabled=True, llm_chat_api_key="isolated"))
    stack = ctx.memory.for_world(ctx.access.owner().world_id)
    ctx.clock.now = lambda: datetime(2026, 11, 29, 14, tzinfo=ctx.clock.tz)
    ctx._can_deliver = Mock(return_value=True)
    ctx.screen.look = AsyncMock(return_value={"seen": True, "description": "角色正坐在篝火旁", "at": "fixture"})
    ctx.desktop_bridge = Mock()
    ctx.models.chat = AsyncMock(return_value=ChatResult(text='{"text":"她在火边坐了会儿。"}'))
    ctx.client.send_private_msg = AsyncMock(return_value=17)
    for i in range(30):
        stack.record_message(ctx.access.owner().key, "user", f"历史-{i:02d}")
    recall = Mock(wraps=stack.recall)
    stack.recall = recall
    try:
        await ctx._job_game_screen()
        ctx.screen.look.assert_not_awaited()
        ctx.settings.resource_game_mode = True
        await ctx._job_game_screen()
        ctx.screen.look.assert_not_awaited()
        ctx._next_game_look = 0
        await ctx._job_game_screen()
        await ctx._job_game_screen()
        ctx.screen.look.assert_awaited_once_with(game=True)
        assert recall.call_args.kwargs["compact"]
        context = ctx.models.chat.call_args.args[1]
        assert len(context) == 17
        assert "历史-15" in context[1]["content"]
        assert "篝火" in context[-1]["content"]
        ctx.desktop_bridge.reply.assert_called_once()
    finally:
        await ctx.llm_client.close()
        await ctx.memory.stop()


@pytest.mark.asyncio
async def test_game_screen_skips_static_frames_and_never_sends_reference(tmp_path):
    ctx = build(Settings(_env_file=None, data_dir=tmp_path, allowed_users=[812345],
                         resource_game_mode=True, screen_watch_enabled=True, llm_chat_api_key="isolated"))
    owner = ctx.access.owner()
    ctx.clock.now = lambda: datetime(2026, 12, 1, 19, tzinfo=ctx.clock.tz)
    ctx._can_deliver = Mock(return_value=True)
    ctx.screen._foreground = lambda: ("Game", "game")

    image = Image.new("RGB", (320, 180), "navy")

    def capture():
        buffer = BytesIO()
        image.save(buffer, format="JPEG")
        return buffer.getvalue()

    ctx.screen._capture = capture
    ctx.screen.vision = Mock(describe_bytes=AsyncMock(return_value=Mock(description="比赛画面", ok=True)))
    ctx.models.chat = AsyncMock(side_effect=[ChatResult(text="[[139]]"),
                                             ChatResult(text='{"reply_bubbles":["到下一关了。[[140]]","另一句。"],"text":""}')])
    ctx.desktop_bridge = Mock()
    ctx.client.send_private_msg = AsyncMock(return_value=17)
    stack = ctx.memory.for_world(owner.world_id)
    stack.record_message(owner.key, "assistant", "[[138]]")
    try:
        ctx._next_game_look = 0
        assert await ctx._job_game_screen() == "本次没有可发送的台词"
        assert all("[[138]]" not in m["content"] for m in ctx.models.chat.call_args.args[1])
        ImageDraw.Draw(image).rectangle((308, 170, 315, 174), fill="white")
        ctx._next_game_look = 0
        assert "画面无明显变化" in await ctx._job_game_screen()
        ctx.screen.vision.describe_bytes.assert_awaited_once()
        ctx.models.chat.assert_awaited_once()
        ctx.client.send_private_msg.assert_not_awaited()
        ctx.desktop_bridge.reply.assert_not_called()

        image.paste("darkgreen", (50, 20, 275, 150))
        ctx._next_game_look = 0
        assert await ctx._job_game_screen() == "游戏观察发言：confirmed"
        ctx.client.send_private_msg.assert_awaited_once()
        assert ctx.desktop_bridge.reply.call_args.args[-1] == "到下一关了。"
        assert stack.recent_history(owner.key, limit=1)[0]["content"] == "到下一关了。"
    finally:
        await ctx.llm_client.close()
        await ctx.memory.stop()


@pytest.mark.asyncio
async def test_switch_cadence_and_cancel_stale_observation(tmp_path):
    import asyncio
    import time

    ctx = build(Settings(_env_file=None, data_dir=tmp_path, allowed_users=[812345],
                         screen_watch_enabled=True, resource_game_mode=True, llm_chat_api_key="isolated"))
    ctx._can_deliver = Mock(return_value=True)
    ctx.clock.now = lambda: datetime(2026, 11, 29, 14, tzinfo=ctx.clock.tz)
    started, release = asyncio.Event(), asyncio.Event()

    async def wait_for_frame(**kwargs):
        started.set()
        await release.wait()
        return {"seen": True, "description": "篝火", "at": "test"}

    ctx.screen.look = wait_for_frame
    ctx.models.chat = AsyncMock()
    try:
        await ctx._job_game_screen()
        assert 895 < ctx._next_game_look - time.monotonic() <= 900
        ctx.settings.game_screen_frequency = "high"
        await ctx._job_game_screen()
        assert 55 < ctx._next_game_look - time.monotonic() <= 60
        ctx._next_game_look = 0
        inflight = asyncio.create_task(ctx._job_game_screen())
        await asyncio.wait_for(started.wait(), 3)
        assert not ctx._dialog_lock.locked()
        assert "尚未完成" in await ctx._job_game_screen()
        ctx.settings.game_screen_frequency = "low"
        ctx.reset_game_schedule()
        release.set()
        assert "放弃" in await inflight
        ctx.models.chat.assert_not_awaited()
        assert 895 < ctx._next_game_look - time.monotonic() <= 900
    finally:
        release.set()
        await ctx.llm_client.close()
        await ctx.memory.stop()
