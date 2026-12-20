"""表情包管理接口。

采用参考文档的「**文件名即语义标签**」方案：`递黄瓜.png` 的标签就是「递黄瓜」，
模型可以直接在回复里点名要哪一张。这比按情绪目录分类更自然、也更省心——
用户往 `data/stickers/` 里丢一张图，改个名字就完事。

同时兼容旧的「目录名 = 情绪标签」结构，目录参与意图匹配，情绪本身不触发发送。
两者共存，不强迫用户迁移。
"""

from __future__ import annotations

import base64
import re
import shutil
from pathlib import Path
from typing import Any, Literal
from urllib.parse import quote

from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from pydantic import BaseModel, ConfigDict, Field

from app.admin.api import Ctx
from app.companion.visual import LABELS, clean_tags
from app.core.logging import get_logger
from app.qq.media import EMOTION_TAGS, IMAGE_SUFFIXES

log = get_logger("admin.stickers")

router = APIRouter(prefix="/api/stickers", tags=["stickers"])

MAX_UPLOAD_BYTES = 8 * 1024 * 1024
# 文件名里不能有的字符（Windows 最严）
_ILLEGAL = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}


def _safe_name(name: str) -> str:
    cleaned = _ILLEGAL.sub("", name).strip().strip(".")
    if not cleaned:
        raise HTTPException(status_code=400, detail="名字不能为空")
    if cleaned.upper() in _RESERVED:
        raise HTTPException(status_code=400, detail="这个名字是系统保留字")
    return cleaned[:60]


def _strip_ext(name: str) -> str:
    return Path(name).stem


# --------------------------------------------------------------------- 列表


@router.get("")
async def list_stickers(context: Ctx) -> dict[str, Any]:
    """列出所有表情包。同时给出「扁平标签」和「情绪目录」两种视图。"""
    root = context.settings.stickers_dir
    root.mkdir(parents=True, exist_ok=True)

    flat: list[dict[str, Any]] = []
    by_emotion: dict[str, list[dict[str, Any]]] = {}

    for path in sorted(root.iterdir()):
        if path.is_file() and path.suffix.lower() in IMAGE_SUFFIXES:
            flat.append(_entry(path, tag=_strip_ext(path.name), scope="flat"))
        elif path.is_dir():
            files = [item for item in sorted(path.iterdir()) if item.is_file() and item.suffix.lower() in IMAGE_SUFFIXES]
            if files:
                by_emotion[path.name] = [_entry(item, tag=path.name, scope="emotion") for item in files]

    visuals = context.visuals
    catalog = visuals.catalog()
    catalog_by_file = {x["file"]: x for x in catalog}
    for item in flat:
        item.update(catalog_by_file.get(item["name"], {}))
    for group, items in by_emotion.items():
        for item in items:
            item.update(catalog_by_file.get(group + "/" + item["name"], {}))
    return {
        "options": visuals.options,
        "labels": LABELS,
        "history": visuals.history[:40],
        "counts": visuals.counts,
        "directory": str(root),
        "flat": flat,
        "byEmotion": by_emotion,
        "total": len(flat) + sum(len(items) for items in by_emotion.values()),
        "tags": sorted({item["tag"] for item in flat}) + sorted(by_emotion),
        "enabled": context.settings.sticker_enabled,
        "probability": context.settings.sticker_probability,
        "layout": "扁平目录里的文件名就是标签；子目录名当作情绪标签（兼容旧结构）。",
        # 让「频率」那一栏能显示**实际发生**的比例，而不只是设定值——
        # 调概率时最需要看的就是这个。
        "observed": {
            "turns": context.pipeline.stats.get("turns", 0),
            "stickers": context.pipeline.stats.get("stickers", 0),
        },
        # 模型返回的是英文情绪，用户往往用中文命名文件。把对照结果直接给前端，
        # 用户一眼就知道「为什么她从不发惊讶的表情」——是库里没有对得上的图，
        # 而不是概率太低。
        "emotionTags": {key: list(value) for key, value in EMOTION_TAGS.items()},
        "resolvable": {k: next((x["file"] for x in catalog if x["enabled"] and not x["exact_only"]
                                 and v in x["intents"]), "") for k, v in LABELS.items()},
    }


class Options(BaseModel):
    model_config = ConfigDict(extra="forbid")
    allow_solo: bool | None = None
    allow_intent: bool | None = None
    allow_together: bool | None = None
    allow_proactive: bool | None = None
    avoid_recent: int | None = Field(default=None, ge=0, le=20)
    scene_enabled: bool | None = None
    scene_style: Literal["anime_2d", "photo_2_5d"] | None = None


@router.put("/options")
async def save_options(context: Ctx, payload: Options):
    visuals = context.visuals
    visuals.save("options", {**visuals.options, **payload.model_dump(exclude_none=True)})
    return visuals.options


class StickerFields(BaseModel):
    key: str = Field(pattern="^[0-9a-f]{64}$")
    description: str = Field(min_length=1, max_length=100)
    intents: list[str] = Field(max_length=24)
    aliases: list[str] = Field(max_length=24)
    scene: Literal["remote", "together", "both"]
    exact_only: bool
    enabled: bool
    reset: bool = False


@router.put("/entry")
async def edit_entry(context: Ctx, payload: StickerFields):
    fields = payload.model_dump(exclude={"key", "reset"})
    fields["description"] = " ".join(payload.description.split())
    if not fields["description"]:
        raise HTTPException(400, "请填写画面描述")
    for key in ("aliases", "intents"):
        fields[key] = clean_tags(fields[key])
    try:
        context.visuals.edit(payload.key, None if payload.reset else fields)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return {"ok": True}


def _entry(path: Path, *, tag: str, scope: str) -> dict[str, Any]:
    stat = path.stat()
    return {
        "name": path.name,
        "tag": tag,
        "scope": scope,
        "sizeBytes": stat.st_size,
        "url": f"/api/stickers/file/{path.name}" if scope == "flat" else f"/api/stickers/file/{path.parent.name}/{path.name}",
    }


@router.get("/file/{name:path}")
async def get_file(context: Ctx, name: str) -> Any:
    """把图片本身吐出来给前端预览。做了路径逃逸防护。"""
    from fastapi.responses import FileResponse

    root = context.settings.stickers_dir.resolve()
    target = (root / name).resolve()
    if not target.is_relative_to(root) or not target.is_file():
        raise HTTPException(status_code=404, detail="文件不存在")
    return FileResponse(target)


# --------------------------------------------------------------------- 改名


class RenameIn(BaseModel):
    name: str
    tag: str
    optional_new_file: str = ""


@router.post("/rename")
async def rename(context: Ctx, payload: RenameIn) -> dict[str, Any]:
    """改表情包的语义标签 = 改文件名（扩展名不动）。"""
    root = context.settings.stickers_dir
    source = (root / payload.name).resolve()
    if not source.is_relative_to(root.resolve()) or not source.is_file():
        raise HTTPException(status_code=404, detail="文件不存在")

    new_stem = _safe_name(payload.tag)
    target = source.with_name(new_stem + source.suffix)
    if target.exists() and target != source:
        raise HTTPException(status_code=409, detail=f"已经有叫「{new_stem}」的表情包了")

    old = context.visuals.remember_name(payload.name)
    source.rename(target)
    context.visuals.renamed(old, new_stem)
    context.stickers.reload()
    log.info("表情包改名: %s -> %s", source.name, target.name)
    return {"ok": True, "name": target.name, "tag": new_stem}


# --------------------------------------------------------------------- 增强


@router.post("/upload")
async def upload(
    context: Ctx,
    file: UploadFile = File(...),
    tag: str = Form(default=""),
) -> dict[str, Any]:
    """上传一张表情包。tag 就是文件名（不含扩展名）。"""
    suffix = Path(file.filename or "").suffix.lower()
    if suffix not in IMAGE_SUFFIXES:
        raise HTTPException(status_code=400, detail=f"只支持 {'/'.join(sorted(IMAGE_SUFFIXES))}")

    data = await file.read()
    if not data:
        raise HTTPException(status_code=400, detail="文件是空的")
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="图片太大了（上限 8 MB）")

    stem = _safe_name(tag or _strip_ext(file.filename or "表情"))
    root = context.settings.stickers_dir
    root.mkdir(parents=True, exist_ok=True)

    target = root / f"{stem}{suffix}"
    counter = 2
    while target.exists():
        target = root / f"{stem}_{counter}{suffix}"
        counter += 1

    target.write_bytes(data)
    context.stickers.reload()
    log.info("上传表情包: %s (%d KB)", target.name, len(data) // 1024)
    return {"ok": True, "name": target.name, "tag": target.stem, "sizeBytes": len(data)}


class DeleteIn(BaseModel):
    name: str


@router.post("/delete")
async def delete(context: Ctx, payload: DeleteIn) -> dict[str, Any]:
    root = context.settings.stickers_dir.resolve()
    target = (root / payload.name).resolve()
    if not target.is_relative_to(root) or not target.is_file():
        raise HTTPException(status_code=404, detail="文件不存在")
    target.unlink()
    context.stickers.reload()
    return {"ok": True}


class CreateEmotionDirIn(BaseModel):
    emotion: str


@router.post("/emotion-dir")
async def create_emotion_dir(context: Ctx, payload: CreateEmotionDirIn) -> dict[str, Any]:
    """建一个情绪目录（兼容旧结构时用）。"""
    name = _safe_name(payload.emotion)
    target = context.settings.stickers_dir / name
    target.mkdir(parents=True, exist_ok=True)
    context.stickers.reload()
    return {"ok": True, "path": str(target)}


# --------------------------------------------------------------------- 预览


@router.post("/test")
async def test_pick(context: Ctx, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """按标签试抽一张，看看到底会发什么出去。"""
    tag = str((payload or {}).get("tag") or ("calm" if not payload else ""))
    opts = payload or {}
    intent = opts.get("mode") == "intent" or ("mode" not in opts and tag in EMOTION_TAGS)
    selection = context.visuals.select(tag="" if intent else tag, intent=tag if intent else "",
                                       scene="together" if opts.get("scene") == "together" else "remote",
                                       solo=bool(opts.get("solo")), proactive=bool(opts.get("proactive")))
    item = selection.item
    result = {"ok": bool(item), "tag": tag, "note": selection.reason, "size": selection.size}
    if item:
        result.update(name=item["file"], url="/api/stickers/file/" + quote(item["file"]))
    return result


class ImportIn(BaseModel):
    """把一批图片按 base64 批量导入（用于从别处一次性搬过来）。"""

    files: list[dict[str, str]]


@router.post("/import")
async def bulk_import(context: Ctx, payload: ImportIn) -> dict[str, Any]:
    root = context.settings.stickers_dir
    root.mkdir(parents=True, exist_ok=True)
    imported = 0
    skipped: list[str] = []

    for item in payload.files[:200]:
        name = _safe_name(str(item.get("name") or ""))
        suffix = Path(name).suffix.lower()
        if suffix not in IMAGE_SUFFIXES:
            skipped.append(name)
            continue
        raw = str(item.get("data") or "")
        if "," in raw[:64] and raw.lstrip().startswith("data:"):
            raw = raw.split(",", 1)[1]
        try:
            data = base64.b64decode(raw, validate=True)
        except (ValueError, TypeError):
            skipped.append(name)
            continue
        if not data or len(data) > MAX_UPLOAD_BYTES:
            skipped.append(name)
            continue
        (root / name).write_bytes(data)
        imported += 1

    context.stickers.reload()
    return {"ok": True, "imported": imported, "skipped": skipped}


@router.post("/open-folder")
async def open_folder(context: Ctx) -> dict[str, Any]:
    """在文件管理器里打开表情包目录，方便直接丢文件进去。"""
    import os
    import subprocess
    import sys

    target = context.settings.stickers_dir
    target.mkdir(parents=True, exist_ok=True)
    try:
        if os.name == "nt":
            os.startfile(str(target))  # type: ignore[attr-defined]  # noqa: S606
        elif sys.platform == "darwin":
            subprocess.Popen(["open", str(target)])  # noqa: S603,S607
        else:
            subprocess.Popen(["xdg-open", str(target)])  # noqa: S603,S607
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"打不开目录：{exc}") from exc
    return {"ok": True, "path": str(target)}


_ = shutil
