"""配置解析：人类写法必须能被读懂。"""

from __future__ import annotations

from datetime import time
from pathlib import Path

from app.config import Settings


def _settings(**kwargs: object) -> Settings:
    # _env_file=None：测试不读真实 .env，避免把本机密钥/白名单带进来
    return Settings(_env_file=None, **kwargs)  # type: ignore[arg-type]


class TestDefaults:
    def test_defaults_are_sane(self) -> None:
        s = _settings()
        # 反向 WS：机器人先起来监听，NapCat 连过来，省掉一堆地址配置
        assert s.onebot_mode == "reverse"
        assert s.onebot_reverse_path == "/ws/onebot"
        # 端口对齐参考规划的 8080
        assert s.admin_port == 8080
        assert s.allow_groups is False
        assert s.allowed_users == []
        assert s.proactive_enabled is True
        # Mortis 默认关闭：她始终是唯一且纯粹的若叶睦
        assert s.mortis_enabled is False
        # 连发消息合并：像真人一样等一会儿再回
        assert s.debounce_seconds > 0

    def test_derived_paths(self, tmp_path: Path) -> None:
        s = _settings(data_dir=tmp_path)
        assert s.db_path == tmp_path / "mutsumi.db"
        assert s.backups_dir == tmp_path / "backups"
        s.ensure_dirs()
        assert s.backups_dir.is_dir()
        assert s.stickers_dir.is_dir()
        assert s.logs_dir.is_dir()


class TestParsing:
    def test_allowed_users_csv(self) -> None:
        s = _settings(allowed_users="10001, 10002 ,10003")
        assert s.allowed_users == [10001, 10002, 10003]

    def test_allowed_users_empty_string(self) -> None:
        assert _settings(allowed_users="").allowed_users == []

    def test_allowed_groups_csv(self) -> None:
        assert _settings(allowed_groups="1,2").allowed_groups == [1, 2]

    def test_sleep_window_crossing_midnight(self) -> None:
        s = _settings(sleep_start="00:30", sleep_end="07:30")
        assert s.sleep_start == time(0, 30)
        assert s.sleep_end == time(7, 30)

    def test_sleep_time_without_minutes(self) -> None:
        assert _settings(sleep_end="8").sleep_end == time(8, 0)


class TestAccess:
    def test_empty_owner_is_not_public(self) -> None:
        assert not _settings().is_user_allowed(999)

    def test_whitelist_enforced(self) -> None:
        s = _settings(allowed_users="42")
        assert s.is_user_allowed(42)
        assert not s.is_user_allowed(43)

    def test_groups_off_by_default(self) -> None:
        assert not _settings().is_group_allowed(1)

    def test_groups_on_with_empty_whitelist(self) -> None:
        assert not _settings(allow_groups=True).is_group_allowed(1)

    def test_group_whitelist(self) -> None:
        s = _settings(allow_groups=True, allowed_groups="7")
        assert not s.is_group_allowed(7)
        assert not s.is_group_allowed(8)


class TestModelSlots:
    def test_slots_are_independent(self) -> None:
        s = _settings(
            llm_chat_model="qwen-plus-character",
            llm_chat_api_key="k1",
            llm_vision_model="qwen3-vl-plus",
            llm_vision_api_key="k2",
        )
        assert s.llm_slot("chat").model == "qwen-plus-character"
        assert s.llm_slot("vision").model == "qwen3-vl-plus"
        assert s.llm_slot("chat").api_key == "k1"
        assert s.llm_slot("vision").api_key == "k2"

    def test_unconfigured_slot(self) -> None:
        assert not _settings(llm_chat_api_key="").llm_slot("chat").configured

    def test_urls(self) -> None:
        slot = _settings(llm_chat_base_url="https://x.test/v1/").llm_slot("chat")
        assert slot.chat_completions_url == "https://x.test/v1/chat/completions"
        assert slot.embeddings_url == "https://x.test/v1/embeddings"

    def test_typing_pacing_projection(self) -> None:
        s = _settings(typing_ms_per_char_min=10, typing_ms_per_char_max=20, max_bubbles=3)
        assert s.typing.ms_per_char_min == 10
        assert s.typing.max_bubbles == 3


class TestProactiveLimit:
    def test_daily_limit_is_not_capped_at_20(self) -> None:
        s = _settings(proactive_daily_max=120)
        assert s.proactive_daily_max == 120

        from app.config import CONFIG_SECTIONS

        fields = {
            field.key: field
            for section in CONFIG_SECTIONS
            for field in section.fields
        }
        assert fields["proactive_daily_max"].maximum is None
