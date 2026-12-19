"""对话管线：用假的模型与发送层跑完整流程。"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, time
from pathlib import Path
from typing import Any

from app.config import Settings
from app.core.clock import Clock
from app.llm.client import ChatResult
from app.llm.pipeline import ConversationHistory, DialogPipeline, Turn
from app.persona.loader import PersonaLoader
from app.qq.models import ImageRef, IncomingMessage
from app.qq.sender import Recipient

# --------------------------------------------------------------------- 测试替身


@dataclass
class FakeModels:
    """按脚本依次返回模型输出。

    `reasoning_script` 用来模拟推理型模型的 `reasoning_content`：
    「只想不答」时它是唯一有内容的地方。
    """

    script: list[str] = field(default_factory=list)
    reasoning_script: list[str] = field(default_factory=list)
    calls: list[list[dict[str, Any]]] = field(default_factory=list)
    available: bool = True

    def is_available(self, name: str) -> bool:
        return self.available

    async def chat(self, name: str, messages: list[dict[str, Any]], **kwargs: Any) -> ChatResult:
        self.calls.append(messages)
        text = self.script.pop(0) if self.script else '{"text":"嗯。","emotion":"calm"}'
        reasoning = self.reasoning_script.pop(0) if self.reasoning_script else ""
        return ChatResult(
            text=text,
            reasoning=reasoning,
            model="fake",
            prompt_tokens=10,
            completion_tokens=5,
            latency_ms=1,
        )


@dataclass
class FakeSender:
    sent: list[tuple[str, str]] = field(default_factory=list)
    reply_tos: list[int | None] = field(default_factory=list)
    allow: bool = True

    async def send_text(self, recipient: Any, text: str, **kwargs: Any) -> bool:
        return await self.send_bubbles(recipient, [text], **kwargs)

    async def send_bubbles(self, recipient: Any, bubbles: list[str], **kwargs: Any) -> bool:
        if not self.allow:
            return False
        self.sent.append((recipient.conversation_id, "\n".join(bubbles)))
        self.reply_tos.append(kwargs.get("reply_to"))
        return True


def _settings(tmp_path: Path) -> Settings:
    return Settings(
        _env_file=None,  # type: ignore[arg-type]
        data_dir=tmp_path,
        timezone="Asia/Shanghai",
        sleep_start="00:30",
        sleep_end="07:30",
        bot_nickname="若叶睦",
    )


def _pipeline(
    tmp_path: Path,
    script: list[str],
    *,
    sender: FakeSender | None = None,
    reasoning: list[str] | None = None,
) -> tuple[DialogPipeline, FakeModels, FakeSender]:
    persona_dir = tmp_path / "persona"
    persona_dir.mkdir(parents=True, exist_ok=True)
    (persona_dir / "mutsumi.md").write_text("你是若叶睦。", encoding="utf-8")

    settings = _settings(tmp_path)
    clock = Clock(settings.timezone, time(0, 30), time(7, 30))
    clock.now = lambda: datetime.now(clock.tz).replace(hour=14)
    models = FakeModels(script=script, reasoning_script=reasoning or [])
    fake_sender = sender or FakeSender()

    pipeline = DialogPipeline(
        settings=settings,
        clock=clock,
        persona=PersonaLoader(persona_dir),
        models=models,  # type: ignore[arg-type]
        sender=fake_sender,  # type: ignore[arg-type]
        history=ConversationHistory(max_turns=6),
    )
    return pipeline, models, fake_sender


def _message(
    text: str = "在干嘛",
    *,
    images: list[ImageRef] | None = None,
    reply_to: int | None = None,
) -> IncomingMessage:
    return IncomingMessage(
        message_id=1,
        user_id=100,
        self_id=200,
        message_type="private",
        text=text,
        segments=[],
        images=images or [],
        sender_name="小林",
        timestamp=0,
        reply_to=reply_to,
    )


# ------------------------------------------------------------------------ 用例


class TestHappyPath:
    async def test_sleep_does_not_call_model_or_reply(self, tmp_path):
        pipeline, models, sender = _pipeline(tmp_path, [])
        pipeline.clock.now = lambda: datetime(2026, 11, 20, 1, tzinfo=pipeline.clock.tz)
        models.available = False
        await pipeline.handle(_message("我先把琴谱放这里"))
        assert not sender.sent
        assert not models.calls
        assert not pipeline.history.recent("private:100")
        queued = _message("醒来再看")
        queued.timestamp = int(datetime(2026, 11, 20, 7, 29, 59, tzinfo=pipeline.clock.tz).timestamp())
        pipeline.clock.now = lambda: datetime(2026, 11, 20, 7, 30, tzinfo=pipeline.clock.tz)
        await pipeline.handle(queued)
        assert not sender.sent

    async def test_delivered_reply_notifies_presentation_once(self, tmp_path):
        pipeline, _models, sender = _pipeline(tmp_path, ['{"text":"嗯，听到了。","emotion":"happy","action":"点头"}'])
        events = []
        def notify(reply, conversation, world, delivered):
            assert sender.sent
            events.append((reply.emotion, conversation, world, delivered))
        pipeline.on_reply = notify
        await pipeline.handle(_message())
        assert len(events) == 1
        assert events[0][:3] == ('happy', 'private:100', 'default')
        assert '听到了' in events[0][3]

    async def test_failed_or_silent_reply_does_not_notify_presentation(self, tmp_path):
        for raw, allow in [('[PASS]', True), ('{"text":"嗯。","emotion":"happy"}', False)]:
            pipeline, _models, _sender = _pipeline(tmp_path, [raw], sender=FakeSender(allow=allow))
            events = []
            pipeline.on_reply = lambda *_args, sink=events: sink.append(True)
            await pipeline.handle(_message())
            assert not events

    async def test_presentation_failure_does_not_change_chat_or_memory(self, tmp_path):
        pipeline, _models, sender = _pipeline(tmp_path, ['{"text":"嗯，听到了。"}'])
        def fail(*_args): raise RuntimeError('desktop unavailable')
        pipeline.on_reply = fail
        await pipeline.handle(_message())
        assert sender.sent and pipeline.history.size('private:100') == 2
        assert pipeline.stats['errors'] == 0

    async def test_replies_and_records_history(self, tmp_path: Path) -> None:
        pipeline, models, sender = _pipeline(
            tmp_path, ['{"text":"练琴。","emotion":"calm","action":"（头也没抬）"}']
        )
        await pipeline.handle(_message())

        assert sender.sent == [("private:100", "（头也没抬）\n练琴。")]
        assert pipeline.history.size("private:100") == 2
        assert pipeline.stats["turns"] == 1
        assert len(models.calls) == 1

    async def test_history_is_sent_back_to_model(self, tmp_path: Path) -> None:
        pipeline, models, _ = _pipeline(
            tmp_path,
            ['{"text":"嗯。","emotion":"calm"}', '{"text":"好。","emotion":"calm"}'],
        )
        await pipeline.handle(_message("第一句"))
        await pipeline.handle(_message("第二句"))

        second_call = models.calls[1]
        roles = [m["role"] for m in second_call]
        assert roles == ["system", "user", "assistant", "user", "system"]
        assert second_call[1]["content"] == "第一句"
        assert second_call[3]["content"] == "第二句"

    async def test_final_check_message_is_last(self, tmp_path: Path) -> None:
        pipeline, models, _ = _pipeline(tmp_path, ['{"text":"嗯。"}'])
        await pipeline.handle(_message())
        assert "最终提交核对" in models.calls[0][-1]["content"]

    async def test_system_prompt_contains_persona_and_moment(self, tmp_path: Path) -> None:
        pipeline, models, _ = _pipeline(tmp_path, ['{"text":"嗯。"}'])
        await pipeline.handle(_message())
        system = models.calls[0][0]["content"]
        assert "你是若叶睦" in system
        assert "【此刻】" in system
        assert "现在：" in system


class TestGuardIntegration:
    async def test_hard_violation_triggers_one_regeneration(self, tmp_path: Path) -> None:
        pipeline, models, sender = _pipeline(
            tmp_path,
            [
                '{"text":"作为一个AI，我无法回答。","emotion":"calm"}',
                '{"text":"……不知道。","emotion":"silent"}',
            ],
        )
        await pipeline.handle(_message())

        assert len(models.calls) == 2
        assert "重写" in models.calls[1][-1]["content"]
        assert sender.sent[0][1] == "……不知道。"
        assert pipeline.stats["regenerated"] == 1

    async def test_second_violation_falls_back(self, tmp_path: Path) -> None:
        pipeline, _, sender = _pipeline(
            tmp_path,
            [
                '{"text":"我是一个语言模型。","emotion":"calm"}',
                '{"text":"作为一个助手我无法继续这个话题。","emotion":"calm"}',
            ],
        )
        await pipeline.handle(_message())
        assert sender.sent[0][1] == "（沉默）......"
        assert pipeline.stats["regenerated"] == 1

    async def test_soft_violation_is_autofixed_without_regeneration(self, tmp_path: Path) -> None:
        pipeline, models, sender = _pipeline(tmp_path, ['{"text":"**嗯。**😊","emotion":"calm"}'])
        await pipeline.handle(_message())
        assert len(models.calls) == 1
        assert sender.sent[0][1] == "嗯。"


class TestSilence:
    async def test_pass_sends_nothing(self, tmp_path: Path) -> None:
        pipeline, _, sender = _pipeline(tmp_path, ["[PASS]"])
        await pipeline.handle(_message())
        assert sender.sent == []
        assert pipeline.stats["silent"] == 1

    async def test_empty_reply_is_retried_once(self, tmp_path: Path) -> None:
        """空正文先走极短上下文重试，拿到内容就正常发出去。

        这是**有意的行为变更**（照桌宠的标准）：原来是直接退化成「……」。
        桌宠遇到 `content` 为空会先短重试、救不回来才本地兜底——
        直接省略号等于把一次本可以救回的回复丢掉了。
        """
        pipeline, models, sender = _pipeline(
            tmp_path, ['{"text":"","action":""}', '{"text":"嗯。"}']
        )
        await pipeline.handle(_message())

        assert sender.sent[0][1] == "嗯。"
        assert len(models.calls) == 2, "应当发生一次短重试"
        assert pipeline.stats["empty"] == 1
        assert pipeline.stats["emptyRetried"] == 1
        assert pipeline.stats["emptyFallback"] == 0

    async def test_empty_reply_falls_back_when_retry_also_empty(self, tmp_path: Path) -> None:
        pipeline, models, sender = _pipeline(tmp_path, ['{"text":""}', '{"text":""}'])
        await pipeline.handle(_message())

        assert sender.sent[0][1] == "（沉默）......"
        assert pipeline.stats["empty"] == 1
        assert pipeline.stats["emptyFallback"] == 1

    async def test_action_only_reply_is_sent(self, tmp_path: Path) -> None:
        pipeline, _, sender = _pipeline(tmp_path, ['{"text":"","action":"（沉默）"}'])
        await pipeline.handle(_message())
        assert sender.sent[0][1] == "（沉默）"


class TestImages:
    async def test_image_only_message_gets_placeholder(self, tmp_path: Path) -> None:
        pipeline, models, _ = _pipeline(tmp_path, ['{"text":"……黄瓜？"}'])
        await pipeline.handle(_message("", images=[ImageRef(file="a.jpg")]))
        from app.vision.recognize import VISION_UNAVAILABLE_PROMPT
        assert VISION_UNAVAILABLE_PROMPT in models.calls[0][-2]["content"]

    async def test_image_does_not_force_a_long_reply(self, tmp_path: Path) -> None:
        pipeline, models, _ = _pipeline(tmp_path, ['{"text":"嗯。"}'])
        await pipeline.handle(_message("", images=[ImageRef(file="a.jpg")]))
        assert "允许明显长一些" not in models.calls[0][0]["content"]
        assert "常态短答说完就停" in models.calls[0][-1]["content"]


class TestFailureModes:
    async def test_unconfigured_chat_slot_does_not_crash(self, tmp_path: Path) -> None:
        pipeline, models, sender = _pipeline(tmp_path, [])
        models.available = False
        await pipeline.handle(_message())
        assert sender.sent[0][1] == "（沉默）......"
        assert pipeline.stats["errors"] == 1

    async def test_model_exception_is_contained(self, tmp_path: Path) -> None:
        pipeline, models, _ = _pipeline(tmp_path, [])

        async def boom(*args: Any, **kwargs: Any) -> ChatResult:
            raise RuntimeError("上游 500")

        models.chat = boom  # type: ignore[method-assign]
        await pipeline.handle(_message())
        assert pipeline.stats["errors"] == 1
        assert "上游 500" in pipeline.snapshot()["lastError"]

    async def test_send_failure_is_logged_not_raised(self, tmp_path: Path) -> None:
        pipeline, _, _ = _pipeline(tmp_path, ['{"text":"嗯。"}'], sender=FakeSender(allow=False))
        await pipeline.handle(_message())
        assert pipeline.stats["turns"] == 1


class TestPromptGuards:
    """从桌宠 prompt 学来的三块机制（整理见 var/tmp/pet_prompt_digest.md）。

    真实事故驱动的：她上一轮写了「黄瓜长好了」，这一轮不回答他的问题，
    又把黄瓜端出来一遍 —— 也就是桌宠明确禁止的「拿生活动作顶替回答」。
    """

    async def test_system_prompt_carries_anti_ooc_rules(self, tmp_path: Path) -> None:
        pipeline, models, _ = _pipeline(tmp_path, ['{"text":"嗯。"}'])
        await pipeline.handle(_message())

        system = models.calls[0][0]["content"]
        assert "【表达底线】" in system
        # 专治「拿动作顶替回答」的那一条必须在
        assert "生活动作顶替回答" in system
        # 禁止第三人称自称（桌宠 L17672）
        assert "第一人称" in system
        # 不许复述历史里的动作/物件（桌宠 L14590）
        assert "【历史使用规则】" in system

    async def test_dedup_lists_actions_she_already_used(self, tmp_path: Path) -> None:
        pipeline, models, _ = _pipeline(
            tmp_path,
            ['{"text":"黄瓜长好了。","action":"（站在院门口，手捏着袖口）"}', '{"text":"嗯。"}'],
        )
        await pipeline.handle(_message("早"))
        await pipeline.handle(_message("在吗"))

        second = models.calls[1][0]["content"]
        assert "【去重】" in second
        assert "站在院门口" in second, "上一轮用过的动作应当进禁止复用清单"

    async def test_no_dedup_line_on_first_turn(self, tmp_path: Path) -> None:
        pipeline, models, _ = _pipeline(tmp_path, ['{"text":"嗯。"}'])
        await pipeline.handle(_message())
        assert "【去重】" not in models.calls[0][0]["content"]

    def test_recent_actions_survives_a_history_without_the_method(self) -> None:
        """去重清单只是锦上添花 —— 历史对象换个实现也必须不炸。

        之前没包防护，`history` 换成 `ConversationHistory` 就让 prompt 组装抛
        AttributeError，**每一条回复都直接失败**。附加信息不该有这种杀伤力。
        """
        from app.llm.pipeline import _recent_actions

        class Bare:
            pass

        assert _recent_actions(Bare(), "private:1") == []


class TestEmptyReplyRecovery:
    """空正文的恢复链：抠思考草稿 → 极短上下文重试 → 本地兜底。

    照桌宠的标准（见 app/llm/recover.py 的模块说明）。
    """

    async def test_recovers_from_thinking_draft(self, tmp_path: Path) -> None:
        """正文空、草稿里有 JSON —— 直接从草稿抠出来用，不必重试。"""
        pipeline, models, sender = _pipeline(
            tmp_path,
            [""],
            reasoning=[
                '他问早上好。要保持克制。输出：{"text":"……早。","emotion":"calm"} 就这样。'
            ],
        )
        await pipeline.handle(_message("早"))

        assert sender.sent[0][1] == "……早。"
        assert len(models.calls) == 1, "草稿能救回来就不该再重试"
        assert pipeline.stats["reasoningRecovered"] == 1

    async def test_never_sends_the_thinking_draft_itself(self, tmp_path: Path) -> None:
        """**关键回归**：草稿是散文式推理，绝不能当消息发出去。

        旧代码 `if content is None: content = reasoning_content` 会把草稿塞进正文，
        下游纯文本兜底于是把她的「心里话」发出去 —— 比空回复更糟。
        """
        draft = "他问早上好。我该怎么回答呢。要保持克制，不要热情过头。嗯。"
        pipeline, _, sender = _pipeline(tmp_path, ["", ""], reasoning=[draft, draft])
        await pipeline.handle(_message("早"))

        assert sender.sent[0][1] == "（沉默）......", "失败提示不能外泄草稿"
        assert draft not in sender.sent[0][1]

    async def test_short_retry_drops_history_but_keeps_persona(self, tmp_path: Path) -> None:
        """重试要「极短」——丢掉整段历史；但人设必须留着，否则重试出个不像她的人。"""
        pipeline, models, sender = _pipeline(
            tmp_path, ['{"text":"嗯。"}', "", '{"text":"好。"}']
        )
        await pipeline.handle(_message("第一句"))  # 正常一轮，攒出历史
        await pipeline.handle(_message("第二句"))  # 这一轮主请求返回空正文

        assert len(models.calls) == 3, "正常一次 + 主请求一次 + 短重试一次"
        main_call, retry_call = models.calls[1], models.calls[2]

        assert retry_call[1]["content"] == "第二句"
        assert "短重试" in retry_call[2]["content"]
        # 人设不能丢：丢了就会重试出一个不像她的人，还不如空着
        assert retry_call[0]["role"] == "system" and retry_call[0]["content"]
        # 但历史必须丢：这才是「极短上下文」
        assert len(retry_call) == 3, f"短重试只该有 3 条消息，实际 {len(retry_call)}"
        assert len(retry_call) < len(main_call), "短重试应当比主请求短（历史被丢掉）"

    async def test_pass_is_never_treated_as_an_empty_reply(self, tmp_path: Path) -> None:
        """`[PASS]` 是明确的沉默决定，不能被重试推翻。

        实测踩过：把 `[PASS]` 当空回复送去重试，重试拿回「嗯。」就发了出去。
        """
        pipeline, models, sender = _pipeline(tmp_path, ["[PASS]"])
        await pipeline.handle(_message())

        assert sender.sent == []
        assert len(models.calls) == 1, "[PASS] 不该触发重试"
        assert pipeline.stats["empty"] == 0
        assert pipeline.stats["silent"] == 1


class TestHistoryQueries:
    async def test_history_is_fetched_once_per_turn(self, tmp_path: Path) -> None:
        """一轮对话只该查一次历史。

        以前 prompt 的「去重清单」和 messages 各查一遍数据库，
        每条消息多一次全表排序查询；轮询状态页时更明显。
        """
        pipeline, _models, _sender = _pipeline(
            tmp_path, ['{"text":"嗯。","emotion":"calm"}']
        )
        calls: list[int | None] = []
        original = pipeline.history.recent

        def counting(conversation_id: str, limit: int | None = None) -> list[dict[str, Any]]:
            calls.append(limit)
            return original(conversation_id, limit)

        pipeline.history.recent = counting  # type: ignore[method-assign]

        await pipeline.handle(_message("在吗"))

        assert len(calls) == 1, f"一轮里查了 {len(calls)} 次历史"


class TestKeyInfoInjection:
    async def test_run_prepends_key_info(self, tmp_path: Path) -> None:
        """「关于他」固定块要出现在每轮的回忆块最前面。

        它不参与检索：问「今天吃什么」时检索不会捞「他住在北京」，
        但模型不知道城市就容易编。
        """
        pipeline, _models, _sender = _pipeline(
            tmp_path, ['{"text":"嗯。","emotion":"calm"}']
        )
        pipeline._key_info = lambda **_kwargs: "【关于他】\n- 名字：小林"  # type: ignore[method-assign]

        turn = Turn(conversation_id="private:100", user_content="在吗")
        await pipeline._run(
            _message("在吗"),
            Recipient(user_id=100),
            turn,
            stack=None,
            history=pipeline.history,
        )

        assert "【关于他】" in turn.recalled
        assert "小林" in turn.system_prompt


class TestTypingIndicator:
    async def test_private_chat_shows_and_clears_typing(self, tmp_path: Path) -> None:
        pipeline, _models, sender = _pipeline(
            tmp_path, ['{"text":"嗯。","emotion":"calm"}']
        )
        calls: list[tuple[int, bool]] = []

        class FakeClient:
            async def set_input_status(self, user_id: int, typing: bool) -> bool:
                calls.append((user_id, typing))
                return True

        sender.client = FakeClient()  # type: ignore[attr-defined]

        await pipeline.handle(_message("在吗"))

        assert calls == [(100, True), (100, False)]

    async def test_group_chat_has_no_typing(self, tmp_path: Path) -> None:
        pipeline, _models, sender = _pipeline(
            tmp_path, ['{"text":"嗯。","emotion":"calm"}']
        )
        calls: list[tuple[int, bool]] = []

        class FakeClient:
            async def set_input_status(self, user_id: int, typing: bool) -> bool:
                calls.append((user_id, typing))
                return True

        sender.client = FakeClient()  # type: ignore[attr-defined]
        message = _message("在吗")
        message.message_type = "group"

        await pipeline.handle(message)

        assert calls == []


class TestBoundaryHint:
    def _stack(self, tmp_path: Path):
        from types import SimpleNamespace

        from app.life.boundaries import ensure_defaults
        from app.memory.db import Database
        from app.memory.state import StateStore

        db = Database(tmp_path / "b.db")
        ensure_defaults(db)
        return SimpleNamespace(db=db, state=StateStore(db)), db

    def test_horror_gets_refusal_hint(self, tmp_path: Path) -> None:
        pipeline, _models, _sender = _pipeline(tmp_path, [])
        stack, db = self._stack(tmp_path)
        try:
            hint, verdict = pipeline._boundary(
                stack, _message("今晚一起看恐怖片吧"), pipeline.history
            )
            assert verdict is not None and verdict.allowed is False
            assert "底线" in hint and "拒绝" in hint
        finally:
            db.close()

    def test_ordinary_message_has_no_hint(self, tmp_path: Path) -> None:
        pipeline, _models, _sender = _pipeline(tmp_path, [])
        stack, db = self._stack(tmp_path)
        try:
            hint, verdict = pipeline._boundary(
                stack, _message("今天过得怎么样"), pipeline.history
            )
            assert verdict is None
            assert hint == ""
        finally:
            db.close()


class TestBenchmarkRecord:
    def test_turn_writes_benchmark_row(self, tmp_path: Path) -> None:
        from types import SimpleNamespace

        from app.memory.db import Database

        pipeline, _models, _sender = _pipeline(tmp_path, [])
        db = Database(tmp_path / "bench.db")
        try:
            stack = SimpleNamespace(
                world_id="w1",
                db=db,
                retriever=SimpleNamespace(
                    last_debug={"elapsedMs": 12.5, "chain": {"width": 1, "anchors": 2, "added": 3}}
                ),
            )
            turn = Turn(
                conversation_id="private:100",
                user_content="在吗",
                prompt_tokens=1200,
                completion_tokens=40,
                latency_ms=800,
            )

            pipeline._record_benchmark(turn, stack)

            row = db.query_one("SELECT * FROM benchmark_logs")
            assert row is not None
            assert row["recall_ms"] == 12
            assert row["packets_injected"] == 5
            assert row["read_width"] == 1
            assert row["prompt_tokens"] == 1200
            assert row["total_ms"] == 800
        finally:
            db.close()


class FakeQQClient:
    def __init__(self, payload: dict | None = None, *, error: Exception | None = None) -> None:
        self.payload = payload
        self.error = error
        self.calls: list[tuple[str, dict]] = []

    async def call(self, action: str, params: dict, **kwargs) -> dict:
        self.calls.append((action, params))
        if self.error is not None:
            raise self.error
        return self.payload or {}


class TestQuoteReply:
    async def test_reply_carries_quote_when_user_quoted(self, tmp_path: Path) -> None:
        pipeline, _models, sender = _pipeline(tmp_path, ['{"text":"嗯。"}'])

        await pipeline.handle(_message("这句怎么了", reply_to=999))

        assert sender.reply_tos == [1]

    async def test_no_quote_when_not_replied(self, tmp_path: Path) -> None:
        pipeline, _models, sender = _pipeline(tmp_path, ['{"text":"嗯。"}'])

        await pipeline.handle(_message("普通消息"))

        assert sender.reply_tos == [None]

    async def test_quoted_block_contains_quote_and_neighbours(self, tmp_path: Path) -> None:
        from types import SimpleNamespace

        from app.memory.db import Database

        pipeline, _models, sender = _pipeline(tmp_path, [])
        sender.client = FakeQQClient(
            {
                "message": [{"type": "text", "data": {"text": "被引用的原话"}}],
                "time": 1300,
            }
        )
        db = Database(tmp_path / "quote.db")
        try:
            for epoch, role, content in (
                (600, "user", "五分钟以前的消息"),
                (1100, "user", "引用前一分钟"),
                (1300, "assistant", "被引用的原话"),
                (1500, "user", "引用后三分钟"),
                (2000, "user", "五分钟以后的消息"),
            ):
                db.execute(
                    "INSERT INTO messages(world_id, conversation_id, role, content, iso, epoch)"
                    " VALUES('w1','private:100',?,?,?,?)",
                    (role, content, "2026-10-20T12:00:00", epoch),
                )
            db.execute("UPDATE messages SET onebot_msg_id = 555 WHERE content = '被引用的原话'")
            stack = SimpleNamespace(db=db, world_id="w1")

            block = await pipeline._quoted_block(
                stack, _message("接上文", reply_to=555)
            )

            assert "被引用的原话" in block
            assert "引用前一分钟" in block
            assert "引用后三分钟" in block
            assert "五分钟以前的消息" not in block
            assert "五分钟以后的消息" not in block
        finally:
            db.close()

    async def test_quoted_block_falls_back_to_local_on_get_msg_error(self, tmp_path: Path) -> None:
        from types import SimpleNamespace

        from app.memory.db import Database

        pipeline, _models, sender = _pipeline(tmp_path, [])
        sender.client = FakeQQClient(error=RuntimeError("get_msg down"))
        db = Database(tmp_path / "quote2.db")
        try:
            db.execute(
                "INSERT INTO messages(world_id, conversation_id, role, content, iso, epoch, onebot_msg_id)"
                " VALUES('w1','private:100','user','本地存着的原话','2026-10-20T12:00:00',1300,777)"
            )
            stack = SimpleNamespace(db=db, world_id="w1")

            block = await pipeline._quoted_block(stack, _message("引用", reply_to=777))

            assert "本地存着的原话" in block
        finally:
            db.close()

    async def test_window_is_capped(self, tmp_path: Path) -> None:
        from types import SimpleNamespace

        from app.memory.db import Database

        pipeline, _models, sender = _pipeline(tmp_path, [])
        sender.client = FakeQQClient(error=RuntimeError("offline"))
        db = Database(tmp_path / "quote3.db")
        try:
            for index in range(30):
                db.execute(
                    "INSERT INTO messages(world_id, conversation_id, role, content, iso, epoch, onebot_msg_id)"
                    " VALUES('w1','private:100','user',?,'2026-10-20T12:00:00',?,?)",
                    (f"第{index}句", 1300 + index, 9000 + index),
                )
            stack = SimpleNamespace(db=db, world_id="w1")

            block = await pipeline._quoted_block(stack, _message("引用", reply_to=9000))

            body = block.split("【引用前后五分钟】")[-1]
            lines = [line for line in body.splitlines() if line.strip()]
            assert len(lines) <= 12
            assert len(body) <= 900
        finally:
            db.close()


class TestReminderCapture:
    async def test_reminder_is_stored(self, tmp_path: Path) -> None:
        from types import SimpleNamespace

        from app.memory.db import Database

        pipeline, _models, _sender = _pipeline(tmp_path, [])
        db = Database(tmp_path / "reminders.db")
        try:
            stack = SimpleNamespace(db=db, world_id="w1")

            pipeline._capture_reminder(stack, _message("明天下午三点提醒我交稿"))

            row = db.query_one("SELECT at, text FROM reminders")
            assert row is not None
            assert row["at"].endswith("15:00:00")
            assert "交稿" in row["text"]
        finally:
            db.close()

    async def test_no_reminder_without_time(self, tmp_path: Path) -> None:
        from types import SimpleNamespace

        from app.memory.db import Database

        pipeline, _models, _sender = _pipeline(tmp_path, [])
        db = Database(tmp_path / "reminders2.db")
        try:
            stack = SimpleNamespace(db=db, world_id="w1")
            pipeline._capture_reminder(stack, _message("记得提醒我"))
            assert db.query("SELECT id FROM reminders") == []
        finally:
            db.close()


class TestDeliveredHistory:
    async def test_all_bubbles_are_kept(self, tmp_path):
        pipeline, _, sender = _pipeline(tmp_path, [
            '{"text":"雨停了。琴也收好了。","reply_bubbles":["雨停了。","琴也收好了。"]}'
        ])
        await pipeline.handle(_message())
        history = pipeline.history.recent("private:100")
        assert history[-1]["content"] == sender.sent[-1][1]
        assert "琴也收好了" in history[-1]["content"]

    async def test_failed_reply_is_not_a_shared_memory(self, tmp_path):
        pipeline, _, _ = _pipeline(tmp_path, ['{"text":"雨停了。"}'], sender=FakeSender(allow=False))
        await pipeline.handle(_message())
        history = pipeline.history.recent("private:100")
        assert [item["role"] for item in history] == ["user"]


async def test_explicit_reminder_survives_unavailable_chat_model(tmp_path):
    from app.memory.stack import build

    pipeline, models, _sender = _pipeline(tmp_path, [])
    stack = build(settings=pipeline.settings, clock=pipeline.clock, models=models)
    pipeline.memory = stack
    models.available = False
    await pipeline.handle(_message("10分钟后提醒我交稿"))
    assert stack.db.scalar("SELECT COUNT(*) FROM reminders WHERE sent=0") == 1
    stack.db.close()


def test_dynamic_context_includes_activity_nouns_and_voice_request(tmp_path):
    pipeline, _models, _sender = _pipeline(tmp_path, [])
    block = pipeline._dynamic_block(_message(), recalled="", history=pipeline.history,
                                    activity_line="活动标记", noun_line="专名标记", voice_hint="语音标记")
    assert all(text in block for text in ("活动标记", "专名标记", "语音标记"))
