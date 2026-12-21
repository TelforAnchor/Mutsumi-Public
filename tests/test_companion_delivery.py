from datetime import datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from app.companion.delivery import send
from app.config import Settings
from app.llm.output import parse_reply
from app.llm.protocol import clean_reply
from app.memory.archive import archive_rows
from app.memory.consolidate import Consolidator
from app.qq.sender import Recipient
from app.tts import wants_voice
from app.voice_policy import VoicePreferences

NOW = datetime(2026, 11, 10, 22, tzinfo=ZoneInfo("Asia/Shanghai"))


class Sender:
    delivery_status = "failed"

    def __init__(self, voice_ok=True, unknown=False):
        self.voice_ok = voice_ok
        self.unknown = unknown
        self.sent = []

    async def send_voice(self, recipient, audio, **kwargs):
        self.sent.append(("voice", audio))
        self.delivery_status = "unknown" if self.unknown else "confirmed" if self.voice_ok else "failed"
        return self.voice_ok

    async def send_text(self, recipient, text, **kwargs):
        self.sent.append(("text", text))
        return True


def setup(db, tmp_path, sender=None, synthesis=True):
    stack = SimpleNamespace(db=db, world_id="default")
    settings = Settings(data_dir=tmp_path)
    calls = []

    async def synthesize(text, **kwargs):
        calls.append(text)
        return SimpleNamespace(ok=synthesis, audio=b"audio" if synthesis else b"")

    return {"sender": sender or Sender(), "recipient": Recipient(user_id=1), "stack": stack,
            "settings": settings, "now": NOW,
            "tts": SimpleNamespace(enabled=True, synthesize=synthesize)}, calls


async def test_recording_action_becomes_real_voice_and_is_not_read_aloud(db, tmp_path):
    args, calls = setup(db, tmp_path)
    reply = clean_reply(parse_reply('{"text":"（握紧手机凑近嘴边）晚安。"}'))
    assert reply.delivery_channel == "voice"
    delivered = await send(reply=reply, **args)
    assert delivered.actual == "voice" and delivered.status == "confirmed"
    assert calls == ["晚安。"] and delivered.delivered == ["晚安。"]
    assert len(args["sender"].sent) == 1


async def test_failed_synthesis_removes_false_actions_and_memory_note(db, tmp_path):
    args, _ = setup(db, tmp_path, synthesis=False)
    reply = clean_reply(parse_reply('{"delivery_channel":"voice","text":"（握紧手机凑近嘴边）晚安。","memory_note":"她发了晚安语音"}'))
    result = await send(reply=reply, **args)
    assert result.actual == "text" and result.fallback_reason == "synthesis_failed"
    assert result.delivered == ["晚安。"] and not reply.memory_note
    assert all(kind == "text" for kind, _ in args["sender"].sent)


async def test_unknown_voice_delivery_never_sends_second_text(db, tmp_path):
    args, _ = setup(db, tmp_path, Sender(voice_ok=False, unknown=True))
    result = await send(reply=parse_reply('{"delivery_channel":"voice","text":"晚安。"}'), **args)
    assert result.status == "unknown" and not result.delivered
    assert len(args["sender"].sent) == 1


async def test_text_only_preference_and_new_input_cancel_voice(db, tmp_path):
    args, calls = setup(db, tmp_path)
    preferences = VoicePreferences(db, "default", "private:1")
    current = preferences.state()
    current["mode"] = "text_only"
    preferences.save(current)
    result = await send(reply=parse_reply('{"delivery_channel":"voice","text":"晚安。"}'), **args)
    assert result.actual == "text" and not calls
    result = await send(reply=parse_reply('{"delivery_channel":"voice","text":"晚安。"}'), preflight=lambda: False, **args)
    assert result.status == "cancelled" and not calls


def test_delivery_metadata_reaches_summary_and_archive(store):
    store.add_message("private:1", "assistant", "晚安。", meta={"actual_channel": "voice", "delivery_status": "confirmed"})
    batch = store.unconsolidated_messages()
    assert "语音转写" in Consolidator._format_transcript(batch)
    assert archive_rows(batch)[0]["delivery"]["actual_channel"] == "voice"
    assert wants_voice("晚安语音") is True
    assert wants_voice("语音晚安") is True


async def test_new_input_during_synthesis_discards_old_voice(db, tmp_path):
    args, _ = setup(db, tmp_path)
    valid = [True]

    async def synthesize(*args, **kwargs):
        valid[0] = False
        return SimpleNamespace(ok=True, audio=b"old")

    args["tts"].synthesize = synthesize
    result = await send(reply=parse_reply('{"delivery_channel":"voice","text":"晚安。"}'),
                        preflight=lambda: valid[0], **args)
    assert result.status == "cancelled" and not args["sender"].sent


WATCH_HEAD = "刚才窗边的那个人回头了。"
WATCH_TAIL = "你看，他把没用完的那张车票夹进书里了。"


def test_video_split_preserves_sensitive_boundaries():
    from app.companion.delivery import _watch_parts

    assert _watch_parts(WATCH_HEAD + WATCH_TAIL) == (WATCH_HEAD, WATCH_TAIL)
    for text in ("嗯，我在看。", WATCH_HEAD + "但是，" + WATCH_TAIL, WATCH_HEAD + "19:00，" + WATCH_TAIL,
                 "“" + WATCH_HEAD + WATCH_TAIL + "”"):
        assert _watch_parts(text) == (text,)


async def test_video_split_failure_only_sends_remaining_text(db, tmp_path):
    args, calls = setup(db, tmp_path)
    args["settings"].companion_watch_enabled = True
    args["settings"].companion_watch_activity = "video"

    async def synthesize(text, **kwargs):
        calls.append(text)
        if len(calls) == 2:
            assert args["sender"].sent == [("voice", b"first")]
            return SimpleNamespace(ok=False)
        return SimpleNamespace(ok=True, audio=b"first")

    args["tts"].synthesize = synthesize
    result = await send(reply=parse_reply('{"text":"（抬眼）' + WATCH_HEAD + WATCH_TAIL + '"}'), **args)
    assert (result.status, result.actual) == ("confirmed", "mixed")
    assert calls == result.delivered == [WATCH_HEAD, WATCH_TAIL]
    assert args["sender"].sent == [("voice", b"first"), ("text", WATCH_TAIL)]


async def test_video_never_retries_ambiguous_second_voice(db, tmp_path):
    class Uncertain(Sender):
        async def send_voice(self, *args, **kwargs):
            self.voice_ok = not self.sent
            self.unknown = bool(self.sent)
            return await super().send_voice(*args, **kwargs)

    args, calls = setup(db, tmp_path, Uncertain())
    args["settings"].companion_watch_enabled = True
    args["settings"].companion_watch_activity = "video"
    result = await send(reply=parse_reply('{"text":"' + WATCH_HEAD + WATCH_TAIL + '"}'), **args)
    assert result.status == "unknown" and result.delivered == [WATCH_HEAD]
    assert [kind for kind, _ in args["sender"].sent] == ["voice", "voice"]


async def test_split_disabled_or_single_bubble_stays_whole(db, tmp_path):
    args, calls = setup(db, tmp_path)
    opts = args["settings"]
    opts.companion_watch_enabled = True
    opts.companion_watch_activity = "video"
    line = WATCH_HEAD + WATCH_TAIL
    opts.companion_watch_split_voice = False
    await send(reply=parse_reply('{"text":"' + line + '"}'), **args)
    opts.companion_watch_split_voice = True
    await send(reply=parse_reply('{"text":"' + line + '"}'), max_bubbles=1, **args)
    await send(reply=parse_reply('{"text":"' + line + '"}'), allow_split=False, **args)
    assert calls == [line, line, line]


async def test_video_link_remains_text(db, tmp_path):
    args, calls = setup(db, tmp_path)
    args["settings"].companion_watch_enabled = True
    args["settings"].companion_watch_activity = "video"
    reply = parse_reply('{"text":"视频在这里。https://example.org/watch"}')
    result = await send(reply=reply, **args)
    assert result.actual == "text" and not calls
