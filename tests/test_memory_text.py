"""记忆层文本处理：分词、指纹、时间。"""

from __future__ import annotations

from app.memory import text as T


class TestTokens:
    def test_chinese_becomes_bigrams(self) -> None:
        assert T.tokens("晴天") == "晴天"
        assert T.tokens("今天下雨") == "今天 天下 下雨"

    def test_ascii_words_preserved(self) -> None:
        tokens = T.tokens("guitar 是吉他")
        assert "guitar" in tokens.split()

    def test_mixed(self) -> None:
        tokens = T.tokens("他说 ChatGPT 很好")
        parts = tokens.split()
        assert "chatgpt" in parts
        assert any(len(p) == 2 and not p.isascii() for p in parts)

    def test_punctuation_is_dropped(self) -> None:
        assert "，" not in T.tokens("嗯，好。")
        assert "。" not in T.tokens("嗯，好。")

    def test_empty(self) -> None:
        assert T.tokens("") == ""
        assert T.tokens("   ") == ""
        assert T.tokens("，。！") == ""

    def test_single_char_yields_nothing(self) -> None:
        # 单字构不成 bigram —— 调用方需要走 LIKE 兜底
        assert T.tokens("晴") == ""


class TestMatchExpression:
    def test_builds_or_expression(self) -> None:
        assert T.match_expression("晴天") == '"晴天"'
        assert T.match_expression("今天下雨").count(" OR ") == 2

    def test_single_char_returns_empty(self) -> None:
        assert T.match_expression("晴") == ""

    def test_punctuation_only_returns_empty(self) -> None:
        assert T.match_expression("，。") == ""


class TestFingerprint:
    def test_same_content_same_fingerprint(self) -> None:
        assert T.fingerprint("他住在北京") == T.fingerprint("他住在北京。")

    def test_punctuation_and_space_ignored(self) -> None:
        assert T.fingerprint("下周三 交报告") == T.fingerprint("下周三，交报告！")

    def test_different_content_differs(self) -> None:
        assert T.fingerprint("他住在北京") != T.fingerprint("他住在武汉")

    def test_stable_length(self) -> None:
        assert len(T.fingerprint("任意内容")) == 32


class TestNormalize:
    def test_fullwidth_to_halfwidth(self) -> None:
        assert T.normalize("ＡＢＣ１２３") == "ABC123"

    def test_whitespace_collapsed(self) -> None:
        assert T.normalize("嗯   好\n\n\n啊") == "嗯 好 啊"

    def test_empty(self) -> None:
        assert T.normalize("") == ""
        assert T.normalize("   ") == ""


class TestTruncate:
    def test_short_text_untouched(self) -> None:
        assert T.truncate("嗯。", 10) == "嗯。"

    def test_long_text_gets_suffix(self) -> None:
        out = T.truncate("啊" * 100, 10)
        assert len(out) == 10
        assert out.endswith("…")


class TestNewId:
    def test_prefix_and_uniqueness(self) -> None:
        a = T.new_id("claim")
        b = T.new_id("claim")
        assert a.startswith("claim_")
        assert a != b


class TestToEpoch:
    """时间戳必须显式按配置时区解释。

    这个项目跑在服务/沙箱/计划任务里，进程本地时区并不等于用户时区。
    曾经因为依赖本地时区，让整批导入的记忆整整差了 8 小时。
    """

    def test_explicit_timezone_is_respected(self) -> None:
        from datetime import datetime
        from zoneinfo import ZoneInfo

        shanghai = ZoneInfo("Asia/Shanghai")
        epoch = T.to_epoch("2026-10-14 17:35:38", shanghai)
        expected = datetime(2026, 10, 14, 17, 35, 38, tzinfo=shanghai).timestamp()
        assert epoch == expected

    def test_timezone_changes_the_result(self) -> None:
        from zoneinfo import ZoneInfo

        as_shanghai = T.to_epoch("2026-10-14 17:35:38", ZoneInfo("Asia/Shanghai"))
        as_utc = T.to_epoch("2026-10-14 17:35:38", ZoneInfo("UTC"))
        assert abs(as_shanghai - as_utc) == 8 * 3600

    def test_aware_input_is_not_shifted(self) -> None:
        from zoneinfo import ZoneInfo

        naive = T.to_epoch("2026-10-14 17:35:38", ZoneInfo("Asia/Shanghai"))
        aware = T.to_epoch("2026-10-14T17:35:38+08:00", ZoneInfo("UTC"))
        assert naive == aware

    def test_bad_input_returns_zero(self) -> None:
        assert T.to_epoch("") == 0.0
        assert T.to_epoch("不是时间") == 0.0
        assert T.to_epoch(None) == 0.0  # type: ignore[arg-type]
