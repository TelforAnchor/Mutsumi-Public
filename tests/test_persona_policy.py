"""低预算运行时策略与编译版 prompt 的最小回归。"""

from __future__ import annotations

from types import SimpleNamespace

from app.persona.policy import build_compiled_prompt, build_policy


def _message(text: str) -> SimpleNamespace:
    return SimpleNamespace(text=text, has_image=False)


def _state(**overrides):
    base = {"mood": 0.0, "relationship_stage": ""}
    base.update(overrides)
    return SimpleNamespace(**base)


class TestPolicy:
    def test_tired_close_user_gets_concrete_short_care(self) -> None:
        policy = build_policy(
            _message("今天累死了，加班到现在"),
            state=_state(mood=-20, relationship_stage="亲近"),
            settings=SimpleNamespace(max_bubbles=4, long_reply_max_bubbles=5),
        )

        assert policy.length == "normal"
        assert policy.care == "concrete"
        assert policy.scene == "care_tired"
        assert policy.question == "none"
        assert policy.max_bubbles <= 4

    def test_length_configuration_does_not_expand_the_prompt(self) -> None:
        policy = build_policy(
            _message("我在想要不要跟你说这件事，其实已经想了很久。"),
            settings=SimpleNamespace(max_bubbles=4, long_reply_max_bubbles=5),
        )

        assert policy.length == "minimal"
        assert policy.max_bubbles == 4

    def test_compiled_prompt_has_policy_and_one_card(self) -> None:
        policy = build_policy(
            _message("今天有点累"),
            state=_state(mood=-15, relationship_stage="亲近"),
            settings=SimpleNamespace(max_bubbles=4, long_reply_max_bubbles=5),
        )

        text = build_compiled_prompt(
            dynamic="【此刻】\n- 现在是晚上。",
            policy=policy,
            extra_rules="不要出戏。",
        )

        assert "【此刻】" in text
        assert "【本轮行为】" in text
        assert "【语感卡】" in text
        assert "正例" in text
        assert "反例" in text
        assert "不要出戏" in text
        assert "眉头一直皱着" in text


class TestDefaultEngine:
    def test_default_is_legacy(self) -> None:
        from app.config import Settings

        assert Settings(_env_file=None).persona_engine == "legacy"
