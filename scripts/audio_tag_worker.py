"""音频标签 worker：用 AST（AudioSet）判断乐器/人声/环境声。

由 bot 用便携 runtime 子进程调用，输出一行 JSON。
"""

from __future__ import annotations

import contextlib
import json
import sys


def _utf8_stdio() -> None:
    # Windows 下 sys.stdin/stdout 默认是 GBK；路径里有中文会被当成乱码
    for stream in (sys.stdin, sys.stdout):
        with contextlib.suppress(Exception):
            stream.reconfigure(encoding="utf-8")


def main() -> int:
    _utf8_stdio()
    try:
        payload = json.load(sys.stdin)
        import librosa
        import torch
        from transformers import ASTFeatureExtractor, ASTForAudioClassification

        model_dir = payload["model"]
        extractor = ASTFeatureExtractor.from_pretrained(model_dir)
        model = ASTForAudioClassification.from_pretrained(model_dir)
        device = "cuda" if torch.cuda.is_available() else "cpu"
        model.to(device).eval()
        audio, _sr = librosa.load(payload["audio"], sr=16000, mono=True)
        inputs = extractor(audio, sampling_rate=16000, return_tensors="pt")
        inputs = {key: value.to(device) for key, value in inputs.items()}
        with torch.no_grad():
            logits = model(**inputs).logits
        probs = torch.sigmoid(logits)[0]
        top = torch.topk(probs, k=min(12, probs.shape[0]))
        labels = [
            {"label": model.config.id2label[int(index)], "score": float(score)}
            for score, index in zip(top.values, top.indices)  # noqa: B905
        ]
        result = {"labels": labels, "error": ""}
    except Exception as exc:  # noqa: BLE001
        result = {"labels": [], "error": f"{type(exc).__name__}: {exc}"}
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
