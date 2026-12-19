from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from app.config import LLMSlot, Settings
from app.llm.budget import budgeted_slot, classify, thinking_profile
from app.llm.finalize import voice_script
from app.llm.output import CharacterReply
from app.voice_policy import VoicePreferences


def test_thinking_profiles_respect_explicit_off_and_slot_cap():
    settings = Settings(_env_file=None)
    slot = LLMSlot(base_url='https://example.test', model='qwen-flash', enable_thinking=True, reasoning_effort='high')
    assert classify('晚安') == 'ordinary' and classify('你还记得我们以前的约定吗') == 'complex'
    assert budgeted_slot(slot, 'chat', settings).thinking_budget == 3072
    with thinking_profile('complex'):
        assert budgeted_slot(slot, 'chat', settings).thinking_budget == 12288
        capped = budgeted_slot(slot.model_copy(update={'thinking_budget': 2048}), 'chat', settings)
        assert capped.thinking_budget == 2048 and not capped.reasoning_effort
    assert budgeted_slot(slot, 'summarize', settings).thinking_budget == 12288
    for enabled in (False, None):
        untouched = slot.model_copy(update={'enable_thinking': enabled})
        assert budgeted_slot(untouched, 'chat', settings) is untouched
    other = slot.model_copy(update={'model': 'other-model'})
    assert budgeted_slot(other, 'chat', settings) is other


def test_voice_preferences_are_scoped_and_committed_only_after_delivery(db):
    now = datetime.now()
    pref = VoicePreferences(db, 'a', 'private:1')
    pref.request('发语音', 1, now)
    assert pref.active_request(now) and pref.state()['remaining'] == 1
    pref.note('合成成功但发送失败')
    pref.request('发语音', 1, now)  # 重入不会重置次数
    assert pref.state()['remaining'] == 1
    assert not VoicePreferences(db, 'b', 'private:1').active_request(now)
    assert not VoicePreferences(db, 'a', 'private:2').active_request(now)
    pref.delivered(now)
    assert not pref.active_request(now)
    pref.request('后面几句用语音', 2, now)
    assert pref.state()['remaining'] == 3
    pref.request('不要发语音了', 3, now)
    assert not pref.choose(CharacterReply(text='好。', emotion='happy'), SimpleNamespace(), now, draw=lambda: 0)


@pytest.mark.parametrize('emotion,draw,expected', [('calm', .09, True), ('calm', .11, False), ('happy', .34, True), ('shy', .36, False), ('sad', .19, True), ('worried', .21, False)])
def test_spontaneous_probability_and_cooldown(db, emotion, draw, expected):
    now = datetime.now()
    pref = VoicePreferences(db, 'a', 'private:1')
    reply = CharacterReply(text='我在。', emotion=emotion, affection_signal=-1)
    assert pref.choose(reply, SimpleNamespace(), now, draw=lambda: draw) is expected
    pref.delivered(now)
    assert not pref.choose(reply, SimpleNamespace(), now+timedelta(minutes=4), draw=lambda: 0)
    pref.request('发语音', 1, now)
    assert pref.choose(reply, SimpleNamespace(), now, draw=lambda: 1)


def test_demo_voice_keeps_full_body_and_legacy_cap():
    text = '今天的练习还没有结束。' * 5
    reply = CharacterReply(text='（低头）'+text)
    assert len(voice_script(reply)) <= 24
    assert voice_script(reply, full=True) == text


def test_demo_trimming_preserves_internal_pause_and_long_spoken_body():
    from test_tts import TestAudioTrim

    from app.tts import trim_trailing_silence

    raw = TestAudioTrim._wav([(1, 7), (0, 2), (1, 7), (0, 3)])
    trimmed = trim_trailing_silence(raw, preserve_body=True)
    assert len(raw)*.82 < len(trimmed) < len(raw)*.9


def test_recording_action_cannot_claim_a_voice_was_delivered():
    from app.llm.protocol import clean_reply

    result = clean_reply(CharacterReply(text='（按下录音键并发送语音）晚安。', action='按住语音键'))
    assert result.text == '晚安。' and not result.action


@pytest.mark.parametrize('sent', [True, False])
async def test_real_delivery_commits_request_and_failure_keeps_it(tmp_path, sent):
    from test_pipeline import FakeSender, _message, _pipeline

    from app.services import build
    from app.tts import TTSResult

    class VoiceSender(FakeSender):
        async def send_voice(self, recipient, audio, **kwargs):
            return sent

    pipeline, _, sender = _pipeline(tmp_path, ['{"text":"晚安。"}'], sender=VoiceSender())
    ctx = build(pipeline.settings)
    pipeline.memory = ctx.memory
    pipeline.tts = SimpleNamespace(enabled=True)
    async def synthesize(*args, **kwargs):
        return TTSResult(ok=True, audio=b'wave')
    pipeline.tts.synthesize = synthesize
    async def no_recall(*args, **kwargs): return ''
    pipeline._recall = no_recall
    message = _message('发语音')
    try:
        await pipeline.handle(message)
        pref = VoicePreferences(ctx.memory.db, ctx.memory.world_id, message.conversation_id)
        assert pref.state()['remaining'] == (0 if sent else 1)
        if sent:
            assert pref.state()['last_success'] > 0
        else:
            assert not pref.state()['last_success'] and sender.sent
    finally:
        await ctx.stop()


def test_legacy_voice_migrates_only_when_private_owner_is_unique(db):
    from app.voice_policy import migrate_single_private

    contacts = SimpleNamespace(contacts=lambda: [SimpleNamespace(enabled=True,kind='private',world_id='a',key='private:1')])
    db.set_meta('voice_mode_remaining', '2')
    migrate_single_private(db, contacts)
    pref = VoicePreferences(db, 'a', 'private:1')
    assert pref.state()['remaining'] == 2 and db.get_meta('voice_mode_remaining') == '2'
    pref.set_enabled(False)
    migrate_single_private(db, contacts)
    assert pref.state()['mode'] == 'text_only'
