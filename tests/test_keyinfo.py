"""「关于他」关键信息块：抽取、渲染、以及每轮注入。

桌宠每轮都会把用户档案里最要紧的几条单独摆一遍，不依赖检索命中。
"""

from __future__ import annotations

from dataclasses import dataclass

from app.memory.keyinfo import KeyFact, extract_key_facts, render_key_info


@dataclass
class FakeClaim:
    slot_key: str
    text: str


class TestExtraction:
    def test_slot_keywords_are_recognised(self) -> None:
        claims = [
            FakeClaim("城市", "他住在北京"),
            FakeClaim("age", "25 岁"),
            FakeClaim("生日", "十月十七"),
            FakeClaim("专业", "语言学"),
        ]

        facts = {item.label: item.value for item in extract_key_facts(claims)}

        assert facts["城市"] == "他住在北京"
        assert facts["年龄"] == "25 岁"
        assert facts["生日"] == "十月十七"
        assert facts["职业"] == "语言学"

    def test_text_patterns_cover_missing_slots(self) -> None:
        """槽位乱写时，两条高置信度的文本模式兜底。"""
        claims = [FakeClaim("misc_note", "他住在杭州，今年 22 岁")]

        facts = {item.label: item.value for item in extract_key_facts(claims)}

        assert facts["城市"] == "杭州"
        assert facts["年龄"] == "22 岁"

    def test_generic_work_mention_is_not_a_job(self) -> None:
        """「忙完工作后准备休息」不该被当成职业。

        早先在整段文本里模糊匹配「工作」，结果每条日常作息都变成职业。
        """
        claims = [FakeClaim("habit", "近日降温，窝床保暖，忙完工作后准备休息")]

        facts = extract_key_facts(claims)

        assert all(item.label != "职业" for item in facts)

    def test_duplicate_labels_take_the_first(self) -> None:
        claims = [FakeClaim("城市", "住在北京"), FakeClaim("所在地", "住在武汉")]

        facts = extract_key_facts(claims)

        assert [item.value for item in facts if item.label == "城市"] == ["住在北京"]

    def test_empty_pool(self) -> None:
        assert extract_key_facts([]) == []


class TestRendering:
    def test_private_block_has_name_note_relation(self) -> None:
        block = render_key_info(
            name="小林",
            note="25 岁，语言学",
            relationship="心里唯一的那个位置",
            attitude="在意",
            facts=[KeyFact("城市", "北京")],
        )

        assert "【关于他】" in block
        assert "- 名字：小林" in block
        assert "- 备注：25 岁，语言学" in block
        assert "心里唯一的那个位置" in block
        assert "- 城市：北京" in block

    def test_group_block_says_group_not_name(self) -> None:
        block = render_key_info(name="窝窝屎", kind="group")
        assert "- 群聊：窝窝屎" in block
        assert "- 名字" not in block

    def test_empty_returns_blank(self) -> None:
        assert render_key_info() == ""

    def test_long_values_are_truncated(self) -> None:
        block = render_key_info(note="长" * 300)
        line = next(line for line in block.splitlines() if line.startswith("- 备注"))
        assert len(line) < 120
