"""Isolated send retries and public caption boundaries."""
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from test_m4_moments import ENCODED, NOW
from test_m4_moments import context as moments_context

from app.persona.expression import REGISTER

rig = moments_context


def test_receipts_cover_images_replies_and_reaction_side_effects(rig):
    service = rig.moments
    service.schedule_reaction_to_user_post = Mock()
    service.schedule_reply_to_comment = Mock()
    data = dict(text="一张图", images_data=[ENCODED], location="车站", request_id="test-post-001")
    first = service.create_user_post(**data)
    assert service.create_user_post(**data)["id"] == first["id"]
    service.schedule_reaction_to_user_post.assert_called_once_with(first["id"])
    with pytest.raises(ValueError):
        service.create_user_post(**{**data, "location": "街道"})
    second = service.create_user_post(**{**data, "request_id": "test-post-002"})
    assert second["id"] != first["id"]
    add = service.add_comment
    c = add(first["id"], "user", "真好", request_id="test-comment-001")
    again = add(first["id"], "user", "真好", request_id="test-comment-001")
    assert c["comment"]["id"] == again["comment"]["id"]
    assert len(again["post"]["comments"]) == 1
    assert service.schedule_reply_to_comment.call_count == 1
    with pytest.raises(ValueError):
        add(second["id"], "user", "真好", request_id="test-comment-001")
    service.delete_comment(c["comment"]["id"])
    with pytest.raises(FileNotFoundError):
        add(first["id"], "user", "真好", request_id="test-comment-001")
    service.delete_post(first["id"])
    with pytest.raises(FileNotFoundError):
        service.create_user_post(**data)


async def test_public_voice_and_no_schedule_fallback(rig):
    rig.settings.moments_caption_style = "少用断句"
    rig.models.chat = AsyncMock(return_value=SimpleNamespace(text='{"text":""}'))
    result = await rig.moments.maybe_post_moment(NOW, force=True)
    assert not result["ok"] and not rig.moments.list_posts()
    system, data = rig.models.chat.await_args.args[1]
    assert "普通朋友" in system["content"] and "少用断句" in system["content"]
    assert REGISTER not in system["content"]
    assert "world_ledger" not in json.loads(data["content"])
    await rig.moments._ask("给一条评论回复", {"target": "你好"}, timeout=5, max_tokens=100)
    prompt = rig.models.chat.await_args.args[1][0]["content"]
    assert REGISTER not in prompt and "公开评论区" in prompt and "少用断句" not in prompt
    assert "world_ledger" not in json.loads(rig.models.chat.await_args.args[1][1]["content"])


async def test_editor_can_only_trim_original_sentences(rig):
    text = "发现了花盆底下的小苗。后来出门了。根朝上。"
    service = rig.moments
    ask = service._ask = AsyncMock(return_value={"keep": [1]})
    assert await service._trim_caption(text, source={}) == "发现了花盆底下的小苗。"
    ask.return_value = {"keep": [2, 1, 1]}
    assert await service._trim_caption(text, source={}) == "发现了花盆底下的小苗。后来出门了。"
    ask.return_value = {"keep": []}
    assert not await service._trim_caption(text, source={})
    ask.return_value = {"keep": ["不允许重写"]}
    assert await service._trim_caption(text, source={}) == text
    rig.settings.moments_caption_review = False
    assert await service._trim_caption(text, source={}) == text
    assert ask.await_count == 4
