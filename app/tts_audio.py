"""本地语音的文本输入和无损PCM边界处理，不裁剪中间停顿或拉伸人声。"""

from __future__ import annotations

import io
import re
import wave
from dataclasses import dataclass

import numpy as np


def spoken_text(text: str) -> str:
    text = re.sub(r"[（(][^）)]*[）)]", "", str(text or ""))
    text = re.sub(r"(?:\.{2,}|…+|⋯+)", "，", text)
    text = (
        re.sub(r"[，,]+", "，", text.replace("\n", "，"))
        .lstrip("，,。.!！?？、；;：: \n\t")
        .rstrip("，,、；;：: \n\t")
    )
    text = re.sub(r"([。！？!?])[，,]+", r"\1", text)
    return text if not text or text.endswith(("。", "！", "？", ".", "!", "?")) else text + "。"


@dataclass
class Wav:
    channels: int
    rate: int
    frames: bytes
    first: int
    last: int
    count: int

    @property
    def speech_seconds(self) -> float:
        return (self.last - self.first) / self.rate


def read_wav(data: bytes) -> Wav:
    try:
        with wave.open(io.BytesIO(data), "rb") as w:
            if w.getsampwidth() != 2 or w.getcomptype() != "NONE":
                raise ValueError("语音不是16位PCM WAV")
            channels, rate, count = w.getnchannels(), w.getframerate(), w.getnframes()
            frames = w.readframes(count)
        if not count or rate <= 0 or len(frames) != count * channels * 2:
            raise ValueError("WAV数据不完整")
        samples = np.frombuffer(frames, dtype="<i2").reshape(-1, channels).astype(np.int32)
        active = np.flatnonzero(np.max(np.abs(samples), axis=1) > 2)
        if not len(active):
            raise ValueError("合成音频没有有效声音")
        return Wav(channels, rate, frames, int(active[0]), int(active[-1]) + 1, count)
    except (wave.Error, EOFError) as exc:
        raise ValueError("无法读取合成WAV") from exc


def write_wav(audio: Wav, frames: bytes) -> bytes:
    target = io.BytesIO()
    with wave.open(target, "wb") as w:
        w.setnchannels(audio.channels)
        w.setsampwidth(2)
        w.setframerate(audio.rate)
        w.writeframes(frames)
    return target.getvalue()


def quality_error(audio: Wav, text: str) -> str:
    count = sum(c.isalnum() for c in text)
    duration = audio.speech_seconds
    if duration > max(4.0, count * 0.9 + 2):
        return f"疑似异常拖音：{count}字，有声跨度{duration:.2f}秒"
    if duration < max(0.12, count * 0.035):
        return f"疑似过早结束：{count}字，有声跨度{duration:.2f}秒"
    return ""


def prepare_audio(data: bytes, *, padding_seconds: float = 0.75) -> bytes:
    audio = read_wav(data)
    pad = round(audio.rate * padding_seconds)
    # 仅移除超过1.5秒的近数字静音；保留弱尾音和正文中的任何停顿。
    start = max(0, audio.first - pad) if audio.first > audio.rate * 1.5 else 0
    end = min(audio.count, audio.last + pad) if audio.count - audio.last > audio.rate * 1.5 else audio.count
    before = max(0, pad - (audio.first - start))
    after = max(0, pad - (end - audio.last))
    width = audio.channels * 2
    frames = b"\0" * (before * width) + audio.frames[start * width : end * width] + b"\0" * (after * width)
    return write_wav(audio, frames)


def trim_silent_tail(data: bytes, *, pad_ms: int = 300) -> bytes:
    try:
        audio = read_wav(data)
        end = min(audio.count, audio.last + round(audio.rate * pad_ms / 1000))
        return write_wav(audio, audio.frames[: end * audio.channels * 2])
    except ValueError:
        return data
