"""音频标签：把 AST 的英文 AudioSet 标签翻成她听得懂的中文印象。

不求识别歌名（用户已放弃），只说"像钢琴曲 / 有人在唱歌 / 有雨声"这种。
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from app.companion.modes import game_budget
from app.core.logging import get_logger
from app.core.processes import reap_process

log = get_logger("audio_tags")

WORKER = Path(__file__).resolve().parent.parent / "scripts" / "audio_tag_worker.py"

INSTRUMENTS = {
    "Piano": "钢琴",
    "Electric piano": "电钢琴",
    "Keyboard (musical)": "键盘",
    "Guitar": "吉他",
    "Acoustic guitar": "木吉他",
    "Electric guitar": "电吉他",
    "Bass guitar": "贝斯",
    "Violin": "小提琴",
    "Cello": "大提琴",
    "Double bass": "低音提琴",
    "Drum": "鼓",
    "Snare drum": "军鼓",
    "Hi-hat": "踩镲",
    "Flute": "长笛",
    "Saxophone": "萨克斯",
    "Trumpet": "小号",
    "Harmonica": "口琴",
}
MUSIC = {
    "Music": "音乐",
    "Classical music": "古典乐",
    "Pop music": "流行乐",
    "Rock music": "摇滚",
    "Hip hop music": "嘻哈",
    "Jazz": "爵士",
    "Electronic music": "电子乐",
    "Dance music": "舞曲",
    "Background music": "背景音乐",
    "Ambient music": "氛围音乐",
    "Singing": "歌声",
    "Male singing": "男声",
    "Female singing": "女声",
    "Choir": "合唱",
}
AMBIENT = {
    "Rain": "雨声",
    "Raindrop": "雨滴",
    "Thunder": "雷声",
    "Wind": "风声",
    "Typing": "打字声",
    "Computer keyboard": "键盘声",
    "Outside, rural or natural": "户外环境音",
    "Inside, small room": "室内环境音",
}


def _unique(items: list[str]) -> list[str]:
    out: list[str] = []
    for item in items:
        if item and item not in out:
            out.append(item)
    return out


def describe_labels(labels: list[dict[str, Any]], *, threshold: float = 0.25) -> str:
    """把 worker 返回的标签变成一句中文印象；没有把握就返回空。"""
    chosen = [item for item in labels if float(item.get("score") or 0) >= threshold]
    if not chosen:
        return ""
    instruments = _unique(
        [INSTRUMENTS[str(item["label"])] for item in chosen if str(item["label"]) in INSTRUMENTS]
    )
    music = _unique([MUSIC[str(item["label"])] for item in chosen if str(item["label"]) in MUSIC])
    ambient = _unique([AMBIENT[str(item["label"])] for item in chosen if str(item["label"]) in AMBIENT])

    parts: list[str] = []
    if instruments:
        parts.append("、".join(instruments[:3]))
    if "歌声" in music or "男声" in music or "女声" in music or "合唱" in music:
        parts.append("有人在唱歌")
    elif music:
        parts.append("像一段" + music[0])
    if ambient:
        parts.append("、".join(ambient[:2]))
    if not parts:
        return ""
    return "；".join(parts)


def speech_score(labels: list[dict[str, Any]]) -> float:
    """AST 的 Speech 类分数，用来决定要不要跑 ASR（避免对纯音乐硬转写）。"""
    best = 0.0
    for item in labels:
        label = str(item.get("label") or "")
        if label.startswith("Speech") or label in {"Male speech, man speaking", "Female speech, woman speaking"}:
            best = max(best, float(item.get("score") or 0))
    return best


class AudioTagger:
    def __init__(self, settings: Any) -> None:
        self.settings = settings
        self._last_error = ""
        self._lock = asyncio.Lock()
        self._process: asyncio.subprocess.Process | None = None
        self._closed = False

    @property
    def enabled(self) -> bool:
        return bool(getattr(self.settings, "audio_tags_enabled", False)) and not bool(
            game_budget(self.settings)
        )

    @property
    def python(self) -> str:
        return str(getattr(self.settings, "audio_tag_python", "") or "")

    @property
    def model_dir(self) -> Path:
        value = getattr(self.settings, "audio_tag_model_dir", "")
        return Path(value) if value else Path(getattr(self.settings, "data_dir", "data")) / "Models" / "ast-audioset"

    def available(self) -> bool:
        return (
            self.enabled
            and Path(self.python).exists()
            and self.model_dir.exists()
            and WORKER.exists()
        )

    async def labels(self, audio: Path) -> list[dict[str, Any]]:
        if self._closed or not self.available():
            self._last_error = "音频标签未就绪"
            return []
        async with self._lock:
            if self._closed or not self.available():
                return []
            return await self._labels(audio)

    async def _labels(self, audio: Path) -> list[dict[str, Any]]:
        payload = {"model": str(self.model_dir), "audio": str(audio)}
        timeout = float(getattr(self.settings, "audio_tag_timeout_seconds", 60) or 60)
        process = None
        try:
            process = await asyncio.create_subprocess_exec(
                self.python, str(WORKER), stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            )
            self._process = process
            stdout, stderr = await asyncio.wait_for(
                process.communicate(json.dumps(payload, ensure_ascii=False).encode("utf-8")),
                timeout=timeout,
            )
        except TimeoutError:
            self._last_error = "音频标签超时"
            return []
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self._last_error = f"{type(exc).__name__}: {exc}"
            return []
        finally:
            if process is not None:
                await reap_process(process)
            self._process = None
        text = stdout.decode("utf-8", errors="replace").strip()
        if not text:
            self._last_error = stderr.decode("utf-8", errors="replace")[-200:] or "空输出"
            return []
        try:
            data = json.loads(text.splitlines()[-1])
        except (ValueError, IndexError):
            self._last_error = f"无法解析标签输出: {text[:160]}"
            return []
        if data.get("error"):
            self._last_error = str(data["error"])
            return []
        return list(data.get("labels") or [])

    async def describe(self, audio: Path) -> str:
        try:
            labels = await self.labels(audio)
        except Exception:  # noqa: BLE001
            log.debug("音频标签失败", exc_info=True)
            return ""
        return describe_labels(labels)

    async def shutdown(self) -> None:
        self._closed = True
        # 调用方先收尾使用者；此处只等待单实例分析退出，不跨任务读取管道。
        async with self._lock:
            if self._process is not None:
                await reap_process(self._process)
                self._process = None

    def status(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "available": self.available(),
            "pid": getattr(self._process, "pid", None),
            "busy": self._lock.locked(),
            "modelDir": str(self.model_dir),
            "lastError": self._last_error,
        }
