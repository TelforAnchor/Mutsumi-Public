"""Local PCM playback and short-lived controls for already delivered video replies."""
from __future__ import annotations

import asyncio
import hashlib
import logging
import secrets
import threading
import time

from app.tts_audio import read_wav

log = logging.getLogger("companion.watch_audio")
_output = threading.Event()
_quiet_after = 0.0


def playing():
    return _output.is_set() or time.monotonic() < _quiet_after


class _Track(threading.Event):
    def __init__(self, audio, player):
        super().__init__()
        self.player = player
        self.id = secrets.token_hex(12)
        self.digest = hashlib.sha256(audio).hexdigest()
        self.position = self.duration = 0
        self.paused = 0.0

    def status(self):
        return dict(id=self.id, position=self.position, duration=self.duration,
                    paused=bool(self.paused), volume=self.player.volume)

    def ready(self):
        while self.paused and not self.is_set():
            paused = self.paused
            if paused and time.monotonic() - paused > 120:
                self.set()
                self.player.loop.call_soon_threadsafe(self.player.expire, self)
                return False
            self.wait(.04)
        return not self.is_set()


def _write(audio, stop, onset=None):
    import numpy as np
    import pyaudiowpatch as pyaudio

    global _quiet_after
    wav = read_wav(audio)
    if stop.is_set():
        return
    pa = pyaudio.PyAudio()
    try:
        block = max(1, wav.rate // 25)
        stream = pa.open(format=pyaudio.paInt16, channels=wav.channels, rate=wav.rate, output=True,
                         frames_per_buffer=block)
        try:
            width = wav.channels * 2
            start = max(0, wav.first - wav.rate // 12)
            end = min(wav.count, wav.last + wav.rate // 6)
            stop.duration = round(end * 1000 / wav.rate)
            for pos in range(start, end, block):
                if stop.paused:
                    _output.clear()
                if not stop.ready():
                    break
                _output.set()
                until = min(end, pos + block)
                chunk = wav.frames[pos * width:until * width]
                volume = stop.player.volume
                if volume != 100:
                    chunk = (np.frombuffer(chunk, dtype="<i2") * (volume / 100)).astype("<i2").tobytes()
                stream.write(chunk)
                stop.position = round(until * 1000 / wav.rate)
                if onset and until > wav.first:
                    onset(time.monotonic())
                    onset = None
        finally:
            stream.close()
    finally:
        pa.terminate()
        _quiet_after = time.monotonic() + .3
        _output.clear()


class VideoPlayer:
    def __init__(self):
        self._lock = asyncio.Lock()
        self._tasks = set()
        self._queue = []
        self.loop = None
        self.volume = 100
        self.error = ""

    @property
    def active(self):
        return bool(self._queue)

    def status(self):
        return self._queue[0].status() if self._queue else {}

    def stop(self):
        for track in self._queue:
            track.set()
        self._queue.clear()

    def expire(self, track):
        if self._queue and self._queue[0] is track:
            self.stop()

    def command(self, ident, op, volume=None):
        if not self._queue or self._queue[0].id != ident:
            return False
        track = self._queue[0]
        if op == "volume" and type(volume) is int and 0 <= volume <= 100:
            self.volume = volume
        elif op == "pause":
            track.paused = track.paused or time.monotonic()
        elif op == "resume":
            track.paused = 0
        else:
            return False
        return True

    async def transfer(self, ident, interrupt):
        if not self._queue or self._queue[0].id != ident:
            return []
        tracks = self._queue[:]
        interrupt()
        # Wait for the stream to finish closing before returning the last submitted PCM offset.
        async with self._lock:
            return [dict(key=t.digest, position=t.position) for t in tracks
                    if not t.duration or t.position < t.duration]

    def enqueue(self, audio, onset=None):
        self.loop = asyncio.get_running_loop()
        track = _Track(audio, self)
        self._queue.append(track)
        task = asyncio.create_task(self._play(audio, track, onset), name="video-reply")
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _play(self, audio, track, onset):
        async with self._lock:
            if track.is_set():
                return
            try:
                await asyncio.to_thread(_write, audio, track, onset)
                self.error = ""
            except Exception as exc:
                self.error = type(exc).__name__
                log.warning("本机播放失败，语音仍可手动播放 · %s", self.error)
            finally:
                if track in self._queue:
                    self._queue.remove(track)
