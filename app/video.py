"""视频理解：画面抽帧 + 音轨转写/标签，合成一句文字记忆。

QQ 视频和电脑上播放的视频都走这里：
- QQ：通过 NapCat get_file / URL 拿到文件，再本地抽帧；
- 电脑：媒体音 + 截图那一路单独处理（screen/media），这里主要服务 QQ 视频。
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import io
import math
import shutil
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

import httpx

from app.core.logging import get_logger

log = get_logger("video")

DEFAULT_MAX_SECONDS = 180
DEFAULT_MAX_FRAMES = 6
FRAMES_PER_SHEET = 8


@dataclass
class VideoSummary:
    ok: bool = False
    duration: float = 0.0
    transcript: str = ""
    tags: str = ""
    description: str = ""
    frames: int = 0
    error: str = ""

    def to_prompt(self, scene: str = "remote") -> str:
        intro = "他拿给你当面一起看的视频" if scene == "together" else "他通过聊天软件发来一个视频"
        body = f"（{intro}，约 {self.duration:.0f} 秒"
        details: list[str] = []
        if self.description:
            details.append(f"画面：{self.description}")
        if self.transcript:
            details.append(f"声音里：{self.transcript[:300]}")
        if self.tags:
            details.append(f"听起来：{self.tags}")
        if details:
            body += "；" + "；".join(details)
        return body + "）"


def _contact_sheet(images: list[bytes], columns: int = 2) -> bytes:
    from PIL import Image

    if not images:
        return b""
    loaded = [Image.open(io.BytesIO(data)).convert("RGB") for data in images]
    width = max(image.width for image in loaded)
    height = max(image.height for image in loaded)
    rows = (len(loaded) + columns - 1) // columns
    sheet = Image.new("RGB", (width * columns, height * rows), (245, 245, 245))
    for index, image in enumerate(loaded):
        x = (index % columns) * width
        y = (index // columns) * height
        sheet.paste(image, (x, y))
    buffer = io.BytesIO()
    sheet.save(buffer, format="JPEG", quality=70)
    return buffer.getvalue()


class VideoProcessor:
    def __init__(
        self,
        settings: Any,
        *,
        asr: Any | None = None,
        vision: Any | None = None,
        tags: Any | None = None,
        data_dir: Path | None = None,
    ) -> None:
        self.settings = settings
        self.asr = asr
        self.vision = vision
        self.tags = tags
        self.data_dir = Path(data_dir or getattr(settings, "data_dir", Path("data")))
        self._last_error = ""
        self._successes = 0

    @property
    def ffmpeg(self) -> Path:
        return Path(str(getattr(self.settings, "ffmpeg_path", "") or "ffmpeg"))

    @property
    def ffprobe(self) -> Path:
        return Path(str(getattr(self.settings, "ffprobe_path", "") or "ffprobe"))

    @property
    def max_seconds(self) -> int:
        return int(getattr(self.settings, "video_max_seconds", DEFAULT_MAX_SECONDS) or DEFAULT_MAX_SECONDS)

    @property
    def max_frames(self) -> int:
        return int(getattr(self.settings, "video_max_frames", DEFAULT_MAX_FRAMES) or DEFAULT_MAX_FRAMES)

    @property
    def summary_timeout(self) -> float:
        from app.vision.recognize import DESCRIBE_BUDGET_SECONDS

        return 120 + max(0, math.ceil(self.max_frames / FRAMES_PER_SHEET) - 1) * DESCRIBE_BUDGET_SECONDS

    def available(self) -> bool:
        return all(path.is_file() or shutil.which(str(path)) for path in (self.ffmpeg, self.ffprobe))

    async def _run(self, *args: str, timeout: float = 120.0) -> tuple[int, str]:
        process = None
        try:
            process = await asyncio.create_subprocess_exec(
                *args,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=timeout)
            return process.returncode or 0, (stdout + stderr).decode("utf-8", errors="replace")
        except (TimeoutError, asyncio.CancelledError) as exc:
            if process is not None and process.returncode is None:
                process.kill()
                await process.wait()
            if isinstance(exc, asyncio.CancelledError):
                raise
            return -1, "超时"
        except Exception as exc:  # noqa: BLE001
            return -1, f"{type(exc).__name__}: {exc}"

    async def _probe(self, path: Path) -> float:
        code, output = await self._run(
            str(self.ffprobe),
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=nw=1:nk=1",
            str(path),
            timeout=30,
        )
        try:
            return float(output.strip().splitlines()[0])
        except (ValueError, IndexError):
            return 0.0

    async def summarize(self, video: Path, *, title: str = "") -> VideoSummary:
        if not self.available():
            return VideoSummary(ok=False, error="ffmpeg 不可用")
        work = self.data_dir / "video"
        work.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(prefix="frames-", dir=work) as folder:
            return await self._summarize_file(video, Path(folder))

    async def _summarize_file(self, video: Path, frames_dir: Path) -> VideoSummary:
        audio = frames_dir / "audio.wav"
        duration = await self._probe(video)
        limit = min(duration, self.max_seconds) if duration > 0 else self.max_seconds
        code, _ = await self._run(
            str(self.ffmpeg), "-y", "-i", str(video), "-t", str(limit),
            "-vn", "-ac", "1", "-ar", "16000", str(audio),
        )
        has_audio = code == 0 and audio.is_file() and audio.stat().st_size > 0
        # Pick the first real frame in each time bin, including in short or low-fps clips.
        frame_limit = self.max_frames
        selector = f"select='isnan(prev_selected_t)+gt(floor(t*{frame_limit}/{limit}),floor(prev_selected_t*{frame_limit}/{limit}))'"
        await self._run(
            str(self.ffmpeg), "-y", "-i", str(video), "-t", str(limit), "-an",
            "-vf", f"setpts=PTS-STARTPTS,{selector},scale=640:640:force_original_aspect_ratio=decrease",
            "-vsync", "vfr", "-frames:v", str(frame_limit), str(frames_dir / "frame-%03d.jpg"),
        )
        frame_files = sorted(frames_dir.glob("frame-*.jpg"))
        transcript = ""
        if has_audio and self.asr is not None and getattr(self.asr, "available", lambda: False)():
            result = await self.asr.transcribe(audio)
            if getattr(result, "ok", False):
                transcript = result.text
        tag_text = ""
        if has_audio and self.tags is not None and getattr(self.tags, "available", lambda: False)():
            with contextlib.suppress(Exception):
                tag_text = await self.tags.describe(audio)

        descriptions = []
        if self.vision is not None:
            for start in range(0, len(frame_files), FRAMES_PER_SHEET):
                batch = frame_files[start:start + FRAMES_PER_SHEET]
                with contextlib.suppress(Exception):
                    sheet = _contact_sheet([frame.read_bytes() for frame in batch])
                    described = await self.vision.describe_bytes(
                        sheet, prompt="这是同一段视频按时间先后排列的画面，从左到右、从上到下。简述能看见的动作或场景变化。"
                    )
                    if described.ok and described.description:
                        descriptions.append(f"抽样画面 {start + 1}–{start + len(batch)}：{described.description}")
        description = "；".join(descriptions)
        summary = VideoSummary(
            ok=True,
            duration=duration,
            transcript=transcript,
            tags=tag_text,
            description=description,
            frames=len(frame_files),
        )
        if not transcript and not description and not tag_text:
            summary.ok = False
            summary.error = "没有可用的画面或声音"
            self._last_error = summary.error
        else:
            self._last_error = ""
            self._successes += 1
        return summary

    async def fetch_qq_video(self, client: Any, data: dict[str, Any]) -> Path | None:
        """从 OneBot video segment 的 data 里拿到本地视频文件。

        NapCat 的 `url` 经常只是 QQ 的临时缓存路径，过一会儿就没了；
        所以本地路径不存在时必须再走 get_file 下载。
        """
        directory = self.data_dir / "video"
        directory.mkdir(parents=True, exist_ok=True)
        file_id = str(data.get("file_id") or data.get("file") or "").strip()
        remote = str(data.get("url") or "").strip()
        local = Path(str(data.get("path") or data.get("file") or ""))
        for candidate in (local, Path(remote) if remote else None):
            if candidate is not None and candidate.exists() and candidate.is_file():
                return candidate

        async def _download(url: str) -> Path | None:
            target = directory / f"qq-{hashlib.md5(url.encode()).hexdigest()[:10]}.mp4"
            try:
                async with httpx.AsyncClient(trust_env=False, timeout=120.0, follow_redirects=True) as http:
                    response = await http.get(url)
                    response.raise_for_status()
                    target.write_bytes(response.content)
                return target
            except Exception as exc:  # noqa: BLE001
                self._last_error = f"视频下载失败: {exc}"
                return None

        if file_id:
            payload: dict[str, Any] = {}
            for params in (
                {"file_id": file_id},
                {"file": file_id},
                {"file_id": file_id, "file": file_id},
            ):
                try:
                    payload = await client.call("get_file", params, timeout=60.0, retries=0) or {}
                    break
                except Exception as exc:  # noqa: BLE001
                    self._last_error = f"get_file 失败: {exc}"
                    continue
            maybe_local = Path(str(payload.get("file") or ""))
            if maybe_local.exists() and maybe_local.is_file():
                return maybe_local
            url = str(payload.get("url") or "").strip()
            if url.startswith(("http://", "https://")):
                return await _download(url)
            if payload.get("base64"):
                target = directory / f"qq-{hashlib.md5(file_id.encode()).hexdigest()[:10]}.mp4"
                import base64

                target.write_bytes(base64.b64decode(str(payload["base64"])))
                return target

        if remote.startswith(("http://", "https://")):
            return await _download(remote)
        return None

    def status(self) -> dict[str, Any]:
        return {
            "available": self.available(),
            "ffmpeg": str(self.ffmpeg),
            "maxSeconds": self.max_seconds,
            "maxFrames": self.max_frames,
            "lastError": self._last_error,
            "succeeded": self._successes,
        }
