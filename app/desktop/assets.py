"""为 Cubism 的 JSON 解析器生成缩进副本；模型和纹理始终只读原件。"""
from __future__ import annotations

import hashlib
import json
import os
import re
from decimal import Decimal
from pathlib import Path

_JSON_TOKENS = re.compile(r'"(?:\\.|[^"\\])*"|(-?\d+(?:\.\d+)?[eE][+-]?\d+)')


def cubism_json(body: dict) -> bytes:
    # Cubism 解析器需要换行，并会拒绝科学计数法；只替换数字 token，不改字符串。
    pretty = json.dumps(body, ensure_ascii=False, indent=2, allow_nan=False)
    return (_JSON_TOKENS.sub(lambda m: format(Decimal(m[1]), "f") if m[1] else m[0], pretty) + "\n").encode("utf-8")


def prepare_model(item: dict, data_dir: Path) -> Path:
    source = Path(item["path"])
    home = source.parent.resolve()
    target = data_dir / "cache" / "live2d" / item["id"]
    body = json.loads(source.read_text(encoding="utf-8"))
    fingerprint = hashlib.sha256(source.read_bytes())
    copies: dict[str, bytes] = {}

    def asset(name: str) -> str:
        path = (home / name).resolve()
        if not path.is_relative_to(home) or not path.is_file():
            raise ValueError(f"模型素材缺失或越界：{name}")
        if path.suffix.lower() != ".json":
            return path.as_posix()
        raw = path.read_bytes()
        fingerprint.update(name.encode("utf-8"))
        fingerprint.update(raw)
        copies[name] = cubism_json(json.loads(raw))
        return (target / name).resolve().as_posix()

    refs = body["FileReferences"]
    for key in ("Moc", "Physics", "Pose", "UserData", "DisplayInfo"):
        if refs.get(key):
            refs[key] = asset(refs[key])
    refs["Textures"] = [asset(name) for name in refs.get("Textures", [])]
    for entries in refs.get("Motions", {}).values():
        for entry in entries:
            entry["File"] = asset(entry["File"])
            if entry.get("Sound"):
                entry["Sound"] = asset(entry["Sound"])
    for entry in refs.get("Expressions", []):
        entry["File"] = asset(entry["File"])

    model_path = target / source.name
    marker = target / "source.sha256"
    stamp = "cubism-json-v2:" + fingerprint.hexdigest()
    if (marker.is_file() and marker.read_text(encoding="ascii") == stamp
            and model_path.is_file() and all((target / name).is_file() for name in copies)):
        return model_path
    copies[source.name] = cubism_json(body)
    for name, raw in copies.items():
        path = target / name
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(path.suffix + ".tmp")
        temporary.write_bytes(raw)
        os.replace(temporary, path)
    marker.write_text(stamp, encoding="ascii")
    return model_path
