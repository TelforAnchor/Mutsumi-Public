"""人设加载：顺序、热重载、缺文件容错、拼装结构。"""

from __future__ import annotations

import time
from pathlib import Path

from app.persona.loader import PersonaLoader, build_system_prompt


def _make_persona(tmp_path: Path) -> PersonaLoader:
    (tmp_path / "mutsumi.md").write_text("# 角色卡\n你是若叶睦。", encoding="utf-8")
    (tmp_path / "canon.md").write_text("# 世界观\n月之森。", encoding="utf-8")
    (tmp_path / "style.md").write_text("# 风格\n话很少。", encoding="utf-8")
    return PersonaLoader(tmp_path)


class TestLoad:
    def test_loads_available_layers(self, tmp_path: Path) -> None:
        loader = _make_persona(tmp_path)
        bundle = loader.load()
        assert set(bundle.parts) == {"mutsumi", "canon", "style"}
        assert "你是若叶睦" in bundle.text
        assert bundle.char_count > 0

    def test_missing_layers_are_tolerated(self, tmp_path: Path) -> None:
        (tmp_path / "mutsumi.md").write_text("只有角色卡", encoding="utf-8")
        bundle = PersonaLoader(tmp_path).load()
        assert bundle.parts == {"mutsumi": "只有角色卡"}

    def test_empty_directory(self, tmp_path: Path) -> None:
        bundle = PersonaLoader(tmp_path).load()
        assert bundle.text == ""
        assert bundle.parts == {}

    def test_layer_order_in_output(self, tmp_path: Path) -> None:
        bundle = _make_persona(tmp_path).load()
        assert bundle.text.index("你是若叶睦") < bundle.text.index("月之森") < bundle.text.index("话很少")

    def test_character_card_has_no_extra_heading(self, tmp_path: Path) -> None:
        bundle = _make_persona(tmp_path).load()
        assert bundle.text.startswith("# 角色卡")
        assert "【角色卡】" not in bundle.text
        assert "【世界观】" in bundle.text


class TestHotReload:
    def test_cached_until_mtime_changes(self, tmp_path: Path) -> None:
        loader = _make_persona(tmp_path)
        first = loader.load()
        assert loader.load() is first

    def test_reload_after_write(self, tmp_path: Path) -> None:
        loader = _make_persona(tmp_path)
        first = loader.load()
        time.sleep(0.01)
        (tmp_path / "style.md").write_text("# 风格\n话更少了。", encoding="utf-8")
        second = loader.load()
        assert second is not first
        assert "话更少了" in second.text
        assert second.revision != first.revision

    def test_write_method_invalidates(self, tmp_path: Path) -> None:
        loader = _make_persona(tmp_path)
        loader.load()
        loader.write("style.md".removesuffix(".md"), "# 风格\n新的。")
        assert "新的" in loader.load().text

    def test_write_rejects_unknown_layer(self, tmp_path: Path) -> None:
        loader = _make_persona(tmp_path)
        try:
            loader.write("nope", "x")
        except KeyError:
            pass
        else:  # pragma: no cover
            raise AssertionError("应当拒绝未知人设层")


class TestAssemble:
    def test_dynamic_block_is_appended_and_labelled(self, tmp_path: Path) -> None:
        bundle = _make_persona(tmp_path).load()
        prompt = build_system_prompt(bundle, dynamic="- 现在是晚上", extra_rules="本轮简短")
        assert "【此刻】" in prompt
        assert "- 现在是晚上" in prompt
        assert "【本轮附加要求】" in prompt
        assert prompt.index("你是若叶睦") < prompt.index("【此刻】") < prompt.index("【本轮附加要求】")

    def test_no_dynamic_sections(self, tmp_path: Path) -> None:
        bundle = _make_persona(tmp_path).load()
        prompt = build_system_prompt(bundle)
        assert "【此刻】" not in prompt
