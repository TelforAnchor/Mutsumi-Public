"""One local output stream. Only confirmed, current video replies are played."""
from __future__ import annotations

import asyncio
import logging
import threading
import time

from app.tts_audio import read_wav

log = logging.getLogger("companion.watch_audio")
_output = threading.Event()


def playing():
    return _output.is_set()


def _write(audio, stop, onset=None):
    import pyaudiowpatch as pyaudio

    wav = read_wav(audio)
    if stop.is_set():
        return
    pa = pyaudio.PyAudio()
    try:
        stream = pa.open(format=pyaudio.paInt16, channels=wav.channels, rate=wav.rate, output=True)
        try:
            step = max(1, wav.rate // 25) * wav.channels * 2
            _output.set()
            # Skip extra transport padding only during playback. Keep the original WAV for replay.
            width = wav.channels * 2
            start = max(0, wav.first - wav.rate // 12) * width
            end = min(wav.count, wav.last + wav.rate // 6) * width
            for pos in range(start, end, step):
                if stop.is_set():
                    break
                stream.write(wav.frames[pos:min(pos + step, end)])
                if onset and pos + step > wav.first * width:
                    onset(time.monotonic())
                    onset = None
        finally:
            stream.close()
    finally:
        pa.terminate()
        _output.clear()


class VideoPlayer:
    def __init__(self):
        self._lock = asyncio.Lock()
        self._tasks = set()
        self._stop = threading.Event()
        self.error = ""

    @property
    def active(self):
        return bool(self._tasks)

    def stop(self):
        self._stop.set()

    def enqueue(self, audio, onset=None):
        if self._stop.is_set():
            self._stop = threading.Event()
        task = asyncio.create_task(self._play(audio, self._stop, time.monotonic(), onset), name="video-reply")
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _play(self, audio, stop, at, onset):
        async with self._lock:
            if stop.is_set() or time.monotonic() - at > 15:
                return
            try:
                await asyncio.to_thread(_write, audio, stop, onset)
                self.error = ""
            except Exception as exc:
                self.error = type(exc).__name__
                log.warning("本机播放失败，语音仍可手动播放 · %s", self.error)
