"""发送层的纯函数：分段与清洗。"""

from __future__ import annotations

from app.qq.sender import sanitize_outgoing, split_bubbles


class TestSanitize:
    def test_strips_markdown(self) -> None:
        assert sanitize_outgoing("**嗯。**") == "嗯。"
        assert sanitize_outgoing("这是 `代码` 一样的东西") == "这是 代码 一样的东西"
        assert sanitize_outgoing("## 标题\n内容") == "标题\n内容"
        assert sanitize_outgoing("- 第一项\n- 第二项") == "第一项\n第二项"

    def test_collapses_whitespace(self) -> None:
        assert sanitize_outgoing("嗯。\n\n\n\n好。") == "嗯。\n\n好。"
        assert sanitize_outgoing("嗯   好") == "嗯 好"

    def test_keeps_normal_punctuation(self) -> None:
        assert sanitize_outgoing("……嗯。") == "……嗯。"
        assert sanitize_outgoing("（沉默）") == "（沉默）"


class TestSplitBubbles:
    def test_short_text_is_one_bubble(self) -> None:
        assert split_bubbles("嗯。", max_bubbles=4) == ["嗯。"]

    def test_splits_on_sentence_end(self) -> None:
        text = "今天下雨了。我把琴挪到了里面。黄瓜没事。" + "啊" * 100
        # hard_len is passed explicitly: it is the "do not bother splitting
        # anything shorter than this" threshold, independent of target_len.
        bubbles = split_bubbles(text, max_bubbles=4, target_len=20, hard_len=40)
        assert len(bubbles) >= 2
        assert "".join(bubbles).replace(" ", "") == text.replace(" ", "")

    def test_never_loses_characters(self) -> None:
        text = "。".join(["这是一段相当长的句子内容"] * 30) + "。"
        bubbles = split_bubbles(text, max_bubbles=3, target_len=40)
        assert len(bubbles) <= 3
        assert "".join(bubbles) == text

    def test_respects_max_bubbles(self) -> None:
        text = "啊。" * 200
        bubbles = split_bubbles(text, max_bubbles=2, target_len=10)
        assert len(bubbles) == 2

    def test_empty_text(self) -> None:
        assert split_bubbles("", max_bubbles=4) == []
        assert split_bubbles("   ", max_bubbles=4) == []

    def test_long_unbroken_sentence_is_hard_split(self) -> None:
        text = "啊" * 400
        bubbles = split_bubbles(text, max_bubbles=4, target_len=50, hard_len=100)
        assert len(bubbles) >= 4
        assert "".join(bubbles) == text


class TestVoiceDelivery:
    async def test_send_voice_builds_record_with_reply(self, tmp_path) -> None:
        import pathlib

        from app.config import Settings
        from app.core.ratelimit import DailyBudget
        from app.qq.sender import Recipient, Sender

        class FakeClient:
            def __init__(self) -> None:
                self.payload = None
                self.audio = b""

            async def send_private_msg(self, user_id, payload):
                self.payload = (user_id, payload)
                self.audio = pathlib.Path(payload[-1]["data"]["file"]).read_bytes()
                return {"message_id": 1}

        settings = Settings(_env_file=None, data_dir=tmp_path, log_level="WARNING")
        client = FakeClient()
        sender = Sender(client, settings, DailyBudget(tmp_path / "budget.json", 100))

        ok = await sender.send_voice(Recipient(user_id=100), b"RIFF....", reply_to=42)

        assert ok is True
        user_id, payload = client.payload
        assert user_id == 100
        assert payload[0]["type"] == "reply"
        assert payload[0]["data"]["id"] == "42"
        assert payload[1]["type"] == "record"
        record_path = pathlib.Path(payload[1]["data"]["file"])
        assert client.audio == b"RIFF...."
        assert not record_path.exists()
