"""服装目录和桌宠配置；只读模型原件，配置原子保存。"""
from __future__ import annotations

import json
import os
import re
from functools import lru_cache
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[2]
MODELS_ROOT = PROJECT_ROOT / "data" / "live2d"
LABELS = {
    "adv_live2d_mutsumi_007_casual_spring_01": "春季私服",
    "adv_live2d_mutsumi_007_library_vest_01": "图书馆针织背心 · 长裙",
    "adv_live2d_mutsumi_007_live_01": "舞台服",
    "adv_live2d_mutsumi_007_live_01_mask": "舞台服 · 面具",
    "adv_live2d_mutsumi_007_school_summer_hs": "高中夏季校服",
    "adv_live2d_mutsumi_007_school_winter_hs": "高中冬季校服",
    "adv_live2d_mutsumi_007_school_winter_jhs": "初中冬季校服",
    "live2d_mutsumi_007_live_01": "演出模型 · 完整版",
    "live2d_mutsumi_007_live_01_low": "演出模型 · 轻量版",
}
DEFAULTS = {"enabled": True, "model": "adv_live2d_mutsumi_007_school_winter_hs", "scale": 1.0,
            "x": None, "y": None, "topmost": True, "follow_mouse": True, "locked": False,
            "fps": 60, "visible": True, "auto_react": True, "reaction_contact": "", "models_dir": ""}


def model_root(config: dict, data_dir: Path) -> Path:
    value = config.get("models_dir")
    if value:
        return Path(value).expanduser().resolve()
    return data_dir / "live2d"


@lru_cache(maxsize=4)
def catalog(root: Path = MODELS_ROOT) -> list[dict[str, Any]]:
    items = []
    for path in sorted([*root.glob("*.model3.json"), *root.glob("*/*.model3.json")]):
        try:
            body = json.loads(path.read_text(encoding="utf-8"))
            refs = body["FileReferences"]
            motions = [{"group": group, "index": index, "label": f"{group}" + (f" · {index + 1}" if len(entries) > 1 else "")}
                       for group, entries in refs.get("Motions", {}).items() for index, _entry in enumerate(entries)]
            files = [refs["Moc"], *refs.get("Textures", [])]
            files += [refs[key] for key in ("Physics", "Pose") if refs.get(key)]
            files += [entry["File"] for entries in refs.get("Motions", {}).values() for entry in entries]
            files += [entry["File"] for entry in refs.get("Expressions", [])]
            if any(not (path.parent / name).resolve().is_relative_to(root.resolve()) for name in files):
                continue
            model_id = path.name.removesuffix(".model3.json") if path.parent == root else path.parent.name
            items.append({"id": model_id, "label": LABELS.get(model_id, model_id),
                          "path": str(path.resolve()), "motions": motions,
                          "expressions": [entry["Name"] for entry in refs.get("Expressions", [])],
                          "missing": [name for name in files if not (path.parent / name).is_file()]})
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return items


def normalize(patch: dict[str, Any], current: dict[str, Any] | None = None) -> dict[str, Any]:
    result = {**DEFAULTS, **(current or {})}
    for key in DEFAULTS:
        if key not in patch:
            continue
        value = patch[key]
        if isinstance(DEFAULTS[key], bool):
            if not isinstance(value, bool):
                raise ValueError(f"{key} 必须是开关")
        elif key == "scale":
            value = float(value)
            if not 0.35 <= value <= 2.5:
                raise ValueError("大小应在 35%～250% 之间")
        elif key == "fps":
            value = int(value)
            if value not in (15, 30, 60):
                raise ValueError("帧率仅支持 15、30、60")
        elif key in {"x", "y"}:
            value = None if value is None else max(-50000, min(50000, int(value)))
        elif key in {"models_dir", "model"}:
            if not isinstance(value, str) or len(value) > 1024:
                raise ValueError("模型目录或名称无效")
            value = value.strip()
            if key == "model" and (value in {".", ".."} or re.search(r"[/\\:\x00]", value)):
                raise ValueError("模型应使用目录中的模型名称")
        elif key == "reaction_contact" and (
            not isinstance(value, str) or (value and not re.fullmatch(r"private:\d{1,20}", value))
        ):
            raise ValueError("请选择已启用的关联私聊")
        result[key] = value
    return result


def load(data_dir: Path) -> dict[str, Any]:
    path = data_dir / "desktop_pet.json"
    try:
        return normalize(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError, TypeError):
        return {**DEFAULTS, "enabled": bool(catalog(model_root({}, data_dir)))}


def save(data_dir: Path, config: dict[str, Any]) -> None:
    data_dir.mkdir(parents=True, exist_ok=True)
    path = data_dir / "desktop_pet.json"
    pending = path.with_suffix(".json.tmp")
    pending.write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(pending, path)
