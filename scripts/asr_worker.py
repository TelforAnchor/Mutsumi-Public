"""独立 ASR worker：用桌宠便携 runtime 的 faster-whisper 转写。

两种模式：
- 默认：从 stdin 读一个 JSON，转写一个文件，输出一行 JSON（一次性）；
- `--serve`：常驻，模型只加载一次，之后每行一个请求/响应。

由 bot 通过子进程调用（bot 自己的 venv 不装 torch）。
"""

from __future__ import annotations

import contextlib
import json
import sys
from typing import Any


def _load(payload: dict[str, Any]):
    from faster_whisper import WhisperModel

    return WhisperModel(
        payload["model"],
        device=payload.get("device", "cuda"),
        compute_type=payload.get("compute_type", "float16"),
    )


def _transcribe(model, payload: dict[str, Any]) -> dict[str, Any]:
    try:
        segments, info = model.transcribe(
            payload["audio"],
            language=payload.get("language", "zh"),
            vad_filter=True,
            beam_size=5,
        )
        text = "".join(segment.text for segment in segments).strip()
        return {
            "text": text,
            "language": getattr(info, "language", ""),
            "duration": float(getattr(info, "duration", 0.0) or 0.0),
            "error": "",
        }
    except Exception as exc:  # noqa: BLE001
        return {
            "text": "",
            "language": "",
            "duration": 0.0,
            "error": f"{type(exc).__name__}: {exc}",
        }


def _utf8_stdio() -> None:
    # Windows 下 sys.stdin/stdout 默认是 GBK；路径里有中文会被当成乱码
    for stream in (sys.stdin, sys.stdout):
        with contextlib.suppress(Exception):
            stream.reconfigure(encoding="utf-8")


def main() -> int:
    _utf8_stdio()
    serve = "--serve" in sys.argv
    if not serve:
        try:
            payload = json.load(sys.stdin)
            result = _transcribe(_load(payload), payload)
        except Exception as exc:  # noqa: BLE001
            result = {"text": "", "error": f"{type(exc).__name__}: {exc}"}
        print(json.dumps(result, ensure_ascii=False))
        return 0

    model = None
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            payload = json.loads(line)
        except ValueError:
            print(json.dumps({"error": "bad json"}), flush=True)
            continue
        if payload.get("warmup"):
            try:
                model = _load(payload)
                print(json.dumps({"ready": True}), flush=True)
            except Exception as exc:  # noqa: BLE001
                print(json.dumps({"ready": False, "error": f"{type(exc).__name__}: {exc}"}), flush=True)
            continue
        if model is None:
            try:
                model = _load(payload)
            except Exception as exc:  # noqa: BLE001
                print(json.dumps({"text": "", "error": f"{type(exc).__name__}: {exc}"}), flush=True)
                continue
        print(json.dumps(_transcribe(model, payload), ensure_ascii=False), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
