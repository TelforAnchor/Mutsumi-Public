import io
import wave
from types import SimpleNamespace

import httpx
import numpy as np
import pytest

from app.tts import TTSService
from app.tts_audio import prepare_audio, quality_error, read_wav, spoken_text


def wav(seconds=1, channels=1, tail=0):
    rate = 16000
    x = (np.sin(np.arange(int(rate * seconds)) * 2 * np.pi * 220 / rate) * 12000).astype("<i2")
    x = np.repeat(x[:, None], channels, axis=1)
    x = np.concatenate([x, np.zeros((int(tail * rate), channels), dtype="<i2")])
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setparams((channels, 2, rate, 0, "NONE", "not compressed"))
        w.writeframes(x.tobytes())
    return out.getvalue()


@pytest.mark.parametrize("channels", [1, 2])
def test_padding_preserves_pcm_and_channels(channels):
    original = read_wav(wav(channels=channels))
    padded = read_wav(prepare_audio(wav(channels=channels)))
    offset = (padded.first - original.first) * channels * 2
    assert padded.channels == original.channels
    assert padded.frames[offset : offset + len(original.frames)] == original.frames
    assert padded.first / padded.rate >= 0.749
    assert (padded.count - padded.last) / padded.rate >= 0.749
    assert set(padded.frames[:offset]) == {0}


def test_long_voice_is_not_capped_at_twelve_seconds():
    assert read_wav(prepare_audio(wav(seconds=15))).speech_seconds > 14.9


def test_long_silent_tail_is_trimmed_without_cutting_voice():
    out = read_wav(prepare_audio(wav(tail=8)))
    assert 2.49 < out.count / out.rate < 2.51
    assert out.speech_seconds > 0.99


def test_quiet_tail_is_not_mistaken_for_silence():
    original = wav()
    audio = read_wav(original)
    samples = np.frombuffer(audio.frames, dtype="<i2").copy()
    samples[-8000:] //= 100  # 音量下降40dB，保留弱尾音。
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setparams((1, 2, audio.rate, 0, "NONE", "not compressed"))
        w.writeframes(samples.tobytes())
    assert read_wav(prepare_audio(out.getvalue())).speech_seconds > 0.99


def test_clean_pause_marks_only_for_synthesis():
    assert spoken_text("……你吃饭了吗？") == "你吃饭了吗？"
    assert spoken_text("......太好了！") == "太好了！"
    assert spoken_text("." * 200 + "晚安") == "晚安。"
    assert spoken_text("（低头）......嗯。……明天 8 点。") == "嗯。明天 8 点。"
    assert spoken_text("......") == ""


def test_invalid_and_incomplete_wav_are_rejected():
    with pytest.raises(ValueError):
        read_wav(b"not-wav")
    with pytest.raises(ValueError):
        read_wav(wav()[:-20])
    assert quality_error(read_wav(wav(9)), "嗯。")
    assert quality_error(read_wav(wav(0.15)), "这是一条不应该在瞬间读完的完整长句子。")


async def test_bad_duration_retries_new_seed_and_keeps_full_text(db, tmp_path):
    (tmp_path / "normal").mkdir()
    (tmp_path / "normal/a.wav").write_bytes(b"ref")
    requests = []

    def handler(request):
        import json

        requests.append(json.loads(request.content))
        return httpx.Response(200, content=wav(9 if len(requests) == 1 else 0.5))

    service = TTSService(
        db,
        SimpleNamespace(tts_enabled=True, tts_ref_dir=str(tmp_path)),
        transport=httpx.MockTransport(handler),
    )
    result = await service.synthesize("......嗯。")
    assert result.ok and [r["seed"] for r in requests] == [42, 43]
    assert requests[0]["text"] == requests[1]["text"] == "嗯。"
    assert read_wav(result.audio).first / 16000 >= 0.749


async def test_repeated_bad_audio_returns_text_fallback_not_truncated_audio(db, tmp_path):
    (tmp_path / "normal").mkdir()
    (tmp_path / "normal/a.wav").write_bytes(b"ref")
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(200, content=wav(9))

    service = TTSService(
        db,
        SimpleNamespace(tts_enabled=True, tts_ref_dir=str(tmp_path)),
        transport=httpx.MockTransport(handler),
    )
    result = await service.synthesize("嗯。")
    assert not result.ok and not result.audio and len(calls) == 2
    assert service.stats["failed"] == 1
