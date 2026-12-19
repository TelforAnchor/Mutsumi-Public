import json

import pytest
from test_pipeline import _message, _pipeline

from app.llm.finalize import finalize_reply
from app.llm.output import CharacterReply
from app.llm.protocol import clean_reply, clean_visible


@pytest.mark.parametrize('raw', [
    '……嗯。\n情绪：calm\nAffection_signal: 1\nMemory_note: 内部摘要',
    '……嗯。\n"memory_note": "内部摘要"',
    '……嗯。\nINNER_THOUGHT: 内心',
])
def test_protocol_tail_is_removed(raw):
    assert clean_visible(raw) == '……嗯。'


def test_normal_language_is_not_a_protocol_tail():
    text = '情绪：今天有点低落。\n但想陪你坐一会。'
    assert clean_visible(text) == text


@pytest.mark.parametrize('dots', ['......', '...', '……', '…………'])
def test_new_silence_action_survives_equivalent_punctuation(dots):
    result = finalize_reply(CharacterReply(text='（垂下眼）'+dots), ['（轻轻摇头）……'], limit=3)
    assert not result.fallback and '垂下眼' in result.bubbles[0]


def test_brief_goodnight_can_repeat_without_false_failure():
    result = finalize_reply(CharacterReply(text='晚安，小林。'), ['晚安，小林。'], limit=3)
    assert not result.fallback and result.bubbles == ['晚安，小林。']


def test_all_visible_fields_are_cleaned_without_executing_labels():
    reply = clean_reply(CharacterReply(text='嗯。\nmemory_note: 内部', action='低下头',
                                       bubbles=['嗯。\nAffection_signal: 1'], affection_signal=0))
    assert reply.text == '嗯。' and reply.bubbles == ['嗯。'] and reply.affection_signal == 0


async def test_failure_is_exact_silence_and_not_a_character_memory(tmp_path):
    pipeline, models, sender = _pipeline(tmp_path, ['{}', '{}'])
    await pipeline.handle(_message())
    assert sender.sent == [('private:100', '（沉默）......')]
    assert [r['role'] for r in pipeline.history.recent('private:100')] == ['user']
    assert len(models.calls) == 2


async def test_metadata_json_body_does_not_leak(tmp_path):
    raw = json.dumps({'text': '嗯。\n情绪：calm\nAffection_signal: 1\nMemory_note: 内部'}, ensure_ascii=False)
    pipeline, _, sender = _pipeline(tmp_path, [raw])
    await pipeline.handle(_message())
    assert sender.sent == [('private:100', '嗯。')]


async def test_history_annotations_and_rate_notice_are_not_delivered(tmp_path):
    raw = json.dumps({"reply_bubbles": [
        "用户消息过频，等待后继续。",
        "[原消息时间 2026-12-09T21:02:00]\n[实际交付：文字]\n[原消息场景：同处]\n好，加蛋卷。",
        "[原消息时间 2026-12-09T21:02:00]\n你的慢慢想。想好了再说。",
    ]}, ensure_ascii=False)
    pipeline, _, sender = _pipeline(tmp_path, [raw])
    await pipeline.handle(_message())
    assert sender.sent == [('private:100', '好，加蛋卷。\n你的慢慢想。想好了再说。')]


async def test_rate_notice_without_dialogue_uses_existing_recovery(tmp_path):
    pipeline, models, sender = _pipeline(tmp_path, [
        '用户消息过频，等待后继续。\n用户消息过频，等待后继续。',
        json.dumps({'text': '晚上装好，放冰箱。'}, ensure_ascii=False),
    ])
    await pipeline.handle(_message())
    assert len(models.calls) == 2
    assert sender.sent == [('private:100', '晚上装好，放冰箱。')]
