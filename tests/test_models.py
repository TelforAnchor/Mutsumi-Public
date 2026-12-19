"""消息模型：CQ 码解析、图片收集、会话标识。"""

from __future__ import annotations

from app.qq.models import (
    IncomingMessage,
    collect_images,
    extract_reply_to,
    parse_segments,
    segments_to_text,
)


class TestParseSegments:
    def test_array_format(self) -> None:
        raw = [
            {"type": "text", "data": {"text": "早上好"}},
            {"type": "image", "data": {"file": "a.jpg", "url": "http://x/a.jpg"}},
        ]
        segments = parse_segments(raw)
        assert [s.type for s in segments] == ["text", "image"]
        assert segments_to_text(segments) == "早上好[图片]"

    def test_cq_string_format(self) -> None:
        raw = "嗯[CQ:image,file=b.png]看到了"
        segments = parse_segments(raw)
        assert [s.type for s in segments] == ["text", "image", "text"]
        assert segments_to_text(segments) == "嗯[图片]看到了"

    def test_cq_escapes(self) -> None:
        raw = "[CQ:text,text=a&#91;b&#93;]"
        segments = parse_segments(raw)
        assert segments[0].data["text"] == "a[b]"

    def test_face_and_at(self) -> None:
        raw = [
            {"type": "at", "data": {"qq": "12345"}},
            {"type": "face", "data": {"id": "14"}},
        ]
        segments = parse_segments(raw)
        assert segments_to_text(segments) == "[@][表情]"

    def test_unknown_segments_are_kept(self) -> None:
        raw = [{"type": "json", "data": {"data": "{}"}}]
        segments = parse_segments(raw)
        assert segments[0].type == "json"
        assert segments_to_text(segments) == ""

    def test_garbage_input(self) -> None:
        assert parse_segments(None) == []
        assert parse_segments(42) == []
        assert parse_segments([{"no_type": 1}])[0].type == "unknown"


class TestCollect:
    def test_collect_images(self) -> None:
        segments = parse_segments(
            [
                {"type": "image", "data": {"file": "1.jpg"}},
                {"type": "text", "data": {"text": "看"}},
                {"type": "image", "data": {"file": "2.jpg", "url": "http://x/2.jpg"}},
            ]
        )
        images = collect_images(segments)
        assert len(images) == 2
        assert images[0].file == "1.jpg"
        assert images[1].url == "http://x/2.jpg"
        assert images[0].retrievable

    def test_extract_reply_to(self) -> None:
        segments = parse_segments([{"type": "reply", "data": {"id": "998"}}])
        assert extract_reply_to(segments) == 998

    def test_reply_to_absent(self) -> None:
        assert extract_reply_to(parse_segments("hi")) is None


def _message(**kwargs: object) -> IncomingMessage:
    base: dict[str, object] = {
        "message_id": 1,
        "user_id": 100,
        "self_id": 200,
        "message_type": "private",
        "text": "hi",
        "segments": [],
        "images": [],
        "sender_name": "小林",
        "timestamp": 0,
    }
    base.update(kwargs)
    return IncomingMessage(**base)  # type: ignore[arg-type]


class TestRealText:
    """占位符不是用户说的话，不能当成正文。"""

    def test_strips_image_placeholder(self) -> None:
        from app.qq.models import real_text

        assert real_text("[图片]") == ""

    def test_strips_all_placeholder_kinds(self) -> None:
        from app.qq.models import real_text

        assert real_text("[图片][表情][语音][@]") == ""
        assert real_text("  [图片]  ") == ""

    def test_keeps_real_text_around_placeholder(self) -> None:
        from app.qq.models import real_text

        assert real_text("你看这个[图片]") == "你看这个"
        assert real_text("[图片]好看吗") == "好看吗"

    def test_plain_text_untouched(self) -> None:
        from app.qq.models import real_text

        assert real_text("嗯。") == "嗯。"
        assert real_text("") == ""

    def test_does_not_eat_similar_brackets(self) -> None:
        from app.qq.models import real_text

        # 用户真的打了个方括号词，不该被吞掉
        assert real_text("[图片集] 好看") == "[图片集] 好看"


class TestConversationId:
    def test_private(self) -> None:
        assert _message().conversation_id == "private:100"
        assert _message().is_private

    def test_group(self) -> None:
        message = _message(message_type="group", group_id=555)
        assert message.conversation_id == "group:555"
        assert not message.is_private

    def test_display_text_falls_back(self) -> None:
        from app.qq.models import ImageRef

        assert _message(text="").display_text() == "[非文本消息]"
        assert _message(text="", images=[ImageRef(file="a")]).display_text() == "[图片]"
