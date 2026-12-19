"""识图后的“解释还是回应”策略。"""

from __future__ import annotations

from app.vision.recognize import VisionResult


def test_meme_is_not_explained() -> None:
    result = VisionResult(
        kind="表情包",
        description="一只猫把键盘推下桌",
        text_in_image="无语",
        social_use="只回应，不解释",
    )
    prompt = result.to_prompt()
    assert "表情包" in prompt
    assert "不要解释" in prompt
    assert "无语" in prompt
    assert "猫把键盘推下桌" not in prompt


def test_scene_photo_is_understood_before_speaking() -> None:
    result = VisionResult(
        kind="照片",
        description="雨天窗台，玻璃上有水珠，外面是模糊的街道",
        social_use="简短提及",
    )
    prompt = result.to_prompt()
    assert "雨天窗台" in prompt
    assert "先理解" in prompt
    assert "不要逐条罗列" in prompt


def test_screenshot_keeps_relevant_text() -> None:
    result = VisionResult(
        kind="截图",
        description="培训课程页面",
        text_in_image="Revit 培训 下午三点",
        app_or_game="在线会议",
        social_use="解释",
    )
    prompt = result.to_prompt()
    assert "Revit 培训" in prompt
    assert "在线会议" in prompt
