"""模型输出解析：必须在各种脏输出下活下来。"""

from __future__ import annotations

from app.llm.output import PASS_SENTINEL, parse_reply


class TestCleanJson:
    def test_plain_json(self) -> None:
        reply = parse_reply(
            '{"text":"嗯。","text_ja":"うん。","emotion":"calm","action":"（偏了偏头）",'
            '"affection_signal":1,"send_sticker":"","memory_note":""}'
        )
        assert reply.parse_ok
        assert reply.text == "嗯。"
        assert reply.text_ja == "うん。"
        assert reply.emotion == "calm"
        assert reply.action == "偏了偏头"
        assert reply.affection_signal == 1
        assert not reply.silent

    def test_fenced_json(self) -> None:
        reply = parse_reply('```json\n{"text":"这样啊。","emotion":"calm"}\n```')
        assert reply.parse_ok
        assert reply.text == "这样啊。"

    def test_json_with_leading_chatter(self) -> None:
        reply = parse_reply('好的，我来回应：\n{"text":"好。","emotion":"calm"}\n希望有帮助')
        assert reply.parse_ok
        assert reply.text == "好。"

    def test_json_with_braces_inside_string(self) -> None:
        reply = parse_reply('{"text":"他说「{这样}」","emotion":"calm"}')
        assert reply.parse_ok
        assert reply.text == "他说「{这样}」"


class TestCoercion:
    def test_unknown_emotion_is_warned_but_kept_default(self) -> None:
        reply = parse_reply('{"text":"嗯。","emotion":"ecstatic"}')
        assert reply.emotion == "calm"
        assert any("unknown_emotion" in w for w in reply.warnings)

    def test_affection_signal_is_clamped(self) -> None:
        assert parse_reply('{"text":"a","affection_signal":9}').affection_signal == 1
        assert parse_reply('{"text":"a","affection_signal":-9}').affection_signal == -1

    def test_affection_signal_from_string(self) -> None:
        assert parse_reply('{"text":"a","affection_signal":"+1"}').affection_signal == 1

    def test_list_text_is_joined(self) -> None:
        reply = parse_reply('{"text":["嗯。","好。"],"emotion":"calm"}')
        assert reply.text == "嗯。 好。"


class TestFallbacks:
    def test_plain_text_fallback(self) -> None:
        reply = parse_reply("嗯。")
        assert not reply.parse_ok
        assert reply.text == "嗯。"
        assert "fell_back_to_plain_text" in reply.warnings

    def test_empty_input(self) -> None:
        reply = parse_reply("")
        assert reply.text == ""
        assert reply.silent

    def test_pass_sentinel(self) -> None:
        reply = parse_reply(PASS_SENTINEL)
        assert reply.is_pass
        assert reply.silent
        assert reply.emotion == "silent"

    def test_unclosed_json_falls_back(self) -> None:
        reply = parse_reply('{"text":"嗯。"')
        assert not reply.parse_ok


class TestActionNormalisation:
    def test_multiple_actions_share_one_field(self) -> None:
        reply = parse_reply('{"text":"嗯。","action":"（看向窗外）（叹气）","emotion":"calm"}')
        assert reply.action == "看向窗外；叹气"
        assert reply.text == "嗯。"
        assert reply.outgoing_bubbles() == ["（看向窗外；叹气）\n嗯。"]


class TestOutgoing:
    def test_action_prepended(self) -> None:
        reply = parse_reply('{"text":"嗯。","action":"（看向琴弦）"}')
        assert reply.outgoing() == "（看向琴弦）\n嗯。"

    def test_action_gets_parentheses(self) -> None:
        reply = parse_reply('{"text":"嗯。","action":"看向琴弦"}')
        assert reply.outgoing() == "（看向琴弦）\n嗯。"

    def test_action_only(self) -> None:
        reply = parse_reply('{"text":"","action":"（沉默）"}')
        assert not reply.silent
        assert reply.outgoing() == "（沉默）"

    def test_both_empty(self) -> None:
        reply = parse_reply('{"text":"","action":""}')
        assert reply.silent
        assert reply.outgoing() == ""


class TestBubbleDuplication:
    """同一句话不能被发两遍。

    真实事故：模型同时给了 `text` 和 `reply_bubbles`，两者是同一段话，
    但 `text` 里多了一个换行。旧的子串判断因此认为"text 是气泡没覆盖的新内容"，
    整段追加成第三条气泡，用户收到：

        （站在院门口，手捏着袖口）……早。
        黄瓜长好了，等你来摘。
        ……早。 黄瓜长好了，等你来摘。      ← 重复

    根因是拿**带空白的原文**做子串比较。空格、换行、全角空格都能触发。
    """

    def test_newline_in_text_does_not_duplicate(self) -> None:
        reply = parse_reply(
            '{"action":"（站在院门口，手捏着袖口）",'
            '"text":"……早。\\n黄瓜长好了，等你来摘。",'
            '"reply_bubbles":["……早。","黄瓜长好了，等你来摘。"]}'
        )
        bubbles = reply.outgoing_bubbles()
        assert bubbles == ["（站在院门口，手捏着袖口）……早。", "黄瓜长好了，等你来摘。"]

    def test_space_in_text_does_not_duplicate(self) -> None:
        reply = parse_reply(
            '{"text":"……早。 黄瓜长好了，等你来摘。",'
            '"reply_bubbles":["……早。","黄瓜长好了，等你来摘。"]}'
        )
        assert reply.outgoing_bubbles() == ["……早。", "黄瓜长好了，等你来摘。"]

    def test_identical_text_and_bubbles_stay_two(self) -> None:
        reply = parse_reply(
            '{"text":"……早。黄瓜长好了，等你来摘。",'
            '"reply_bubbles":["……早。","黄瓜长好了，等你来摘。"]}'
        )
        assert reply.outgoing_bubbles() == ["……早。", "黄瓜长好了，等你来摘。"]

    def test_text_superset_of_bubbles_is_skipped(self) -> None:
        # text 把气泡整个包住了（多出「嗯。」）：是同一段话，不能整段再补一条
        reply = parse_reply(
            '{"text":"（看向窗外）好。然后呢？嗯。",'
            '"reply_bubbles":["（看向窗外）好。","然后呢？"]}'
        )
        assert reply.outgoing_bubbles() == ["（看向窗外）好。", "然后呢？"]
        assert reply.text == "\n".join(reply.bubbles)

    def test_extra_text_is_ignored_when_bubbles_present(self) -> None:
        # 模型提供气泡时，兼容字段不能增加一条消息。
        reply = parse_reply(
            '{"text":"还有一句没说完的话。",'
            '"reply_bubbles":["……早。","黄瓜长好了。"]}'
        )
        assert reply.outgoing_bubbles() == [
            "……早。",
            "黄瓜长好了。",
        ]


    def test_paraphrased_text_is_not_appended(self) -> None:
        """真实事故：text 是两条气泡的合并概括（去掉动作、多了省略号）。

        旧逻辑严格比子串，两边互不包含，于是把整段追加成第三条：
            气泡1：（手指划过屏幕）《奇迹之山》。还有，一些简单的。
            气泡2：你要听吗。
            text ：《奇迹之山》。还有，一些简单的。……你要听吗。   ← 不该发
        """
        reply = parse_reply(
            '{"action":"（手指在手机屏幕上划拉着，翻看着吉他谱）",'
            '"text":"《奇迹之山》。还有，一些简单的。……你要听吗。",'
            '"reply_bubbles":["《奇迹之山》。还有，一些简单的。","你要听吗。"]}'
        )

        bubbles = reply.outgoing_bubbles()

        assert len(bubbles) == 2
        assert bubbles[0].startswith("（手指在手机屏幕上划拉着")
        assert reply.text == "\n".join(reply.bubbles)

    def test_new_text_also_cannot_override_bubbles(self) -> None:
        reply = parse_reply(
            '{"text":"对了，明天记得带伞。",'
            '"reply_bubbles":["……早。","黄瓜长好了。"]}'
        )
        bubbles = reply.outgoing_bubbles()
        assert bubbles == ["……早。", "黄瓜长好了。"]


class TestRepeatedBubbles:
    def test_exact_recent_bubble_is_removed(self) -> None:
        from app.llm.output import filter_repeated_bubbles

        assert filter_repeated_bubbles(["嗯。", "今天有点累。"], ["嗯。"]) == ["今天有点累。"]

    def test_internal_duplicate_is_removed(self) -> None:
        from app.llm.output import filter_repeated_bubbles

        assert filter_repeated_bubbles(["在吗？", "在吗？"], []) == ["在吗？"]

    def test_short_but_new_bubble_is_kept(self) -> None:
        from app.llm.output import filter_repeated_bubbles

        assert filter_repeated_bubbles(["好。"], ["嗯。"]) == ["好。"]
