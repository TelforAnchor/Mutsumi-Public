"""Authenticated image studio, generation history and previews."""

from __future__ import annotations

import json
from dataclasses import asdict
from io import BytesIO

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse, Response
from PIL import Image, ImageOps
from pydantic import BaseModel, Field, field_validator

from app.admin.api import Ctx
from app.image_gen import PROVIDER_PRESETS, StyleHint, list_references, reference_path, save_reference
from clients.sync.pictures import picture_path

router = APIRouter(prefix="/api/image-gen", tags=["image-gen"])
_PRIVATE_IMAGE = {"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"}


class IdeaIn(BaseModel):
    idea: str = Field(min_length=1, max_length=2500)
    style_hint: StyleHint = "auto"
    mood: str = Field("", max_length=500)
    activity: str = Field("", max_length=500)
    scene_context: str = Field("", max_length=1500)

    @field_validator("idea")
    @classmethod
    def strip_idea(cls, value: str) -> str:
        if not (value := value.strip()):
            raise ValueError("请输入想画的内容")
        return value


class TestImageIn(IdeaIn):
    prompt_override: str = Field("", max_length=5000)


class RefUploadIn(BaseModel):
    data: str = Field(min_length=16, max_length=18_000_000)


@router.get("/scenes")
def scene_status(context: Ctx):
    return {"items": context.visuals.scenes.recent(), "options": context.visuals.options,
            "enabled": context.settings.image_gen_enabled, "connected": bool(context.visuals.scenes.channels)}


@router.post("/scenes/{event}/cancel")
def cancel_scene(event: str, context: Ctx):
    if not context.visuals.scenes.cancel(event):
        raise HTTPException(409, "当前任务已结束，请刷新")
    return {"ok": True}


def photo_attempts(context):
    db, world = context.image_gen.db, context.image_gen.world_id
    rows = db.query("""SELECT created_at,steps_json FROM companion_runs
        WHERE world_id=? AND steps_json LIKE '%"take_photo"%' AND json_valid(steps_json)
        ORDER BY created_at DESC LIMIT 16""", (world,))
    records = []
    for row in rows:
        for step in json.loads(row["steps_json"]):
            if step.get("tool") != "take_photo" or step.get("cached"):
                continue
            code = step.get("code")
            if key := step.get("picture"):
                confirmed = db.scalar("""SELECT 1 FROM messages WHERE world_id=? AND role='assistant'
                    AND json_valid(meta_json) AND json_extract(meta_json,'$.picture')=?
                    AND json_extract(meta_json,'$.delivery_status')='confirmed' LIMIT 1""", (world, key))
                code = "confirmed" if confirmed else "generated"
            records.append(dict(at=row["created_at"], code=code, shot=step.get("shot"),
                                fields=step.get("fields", []), normalized=step.get("normalized", False)))
    return records


@router.get("/status")
def image_status(context: Ctx) -> dict:
    service = context.image_gen
    settings = context.settings
    return {
        "enabled": settings.image_gen_enabled,
        "chatPhoto": settings.chat_photo_enabled, "photoAttempts": photo_attempts(context),
        "provider": settings.image_gen_provider,
        "model": settings.image_gen_model,
        "baseUrl": settings.image_gen_base_url,
        "resolution": settings.image_gen_resolution,
        "defaultStyle": settings.image_gen_default_style,
        "dailyMax": settings.image_gen_daily_max,
        "unitPriceCny": settings.image_gen_unit_price_cny,
        "dailyBudgetCny": settings.image_gen_daily_budget_cny,
        "useReferences": settings.image_gen_use_references,
        "apiKeyConfigured": bool(settings.image_gen_api_key.strip()),
        "presets": PROVIDER_PRESETS,
        "usage": service.usage_today(),
        "references": asdict(list_references(settings.data_dir)),
        "recent": service.recent_records(limit=24),
    }


@router.post("/translate")
async def translate(body: IdeaIn, context: Ctx) -> dict:
    brief, refs = await context.image_gen.preview(**body.model_dump())
    return {"brief": asdict(brief), "references_selected": refs}


@router.post("/test")
async def test_image(body: TestImageIn, context: Ctx) -> dict:
    result = await context.image_gen.generate(**body.model_dump(), source="testbench", force=True)
    usage = result.pop("usage")
    return {"ok": result["ok"], "record": result if result["id"] is not None else None,
            "usage": usage, "error": result["error"]}


@router.delete("/records/{record_id}")
def delete_image(record_id: int, context: Ctx) -> dict:
    if not context.image_gen.delete_record(record_id):
        raise HTTPException(404, "没有找到这条生成记录")
    return {"ok": True}


@router.post("/refs/{name}")
def upload_reference(name: str, body: RefUploadIn, context: Ctx) -> dict:
    try:
        pack = save_reference(context.settings.data_dir, name, body.data)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return {"ok": True, "references": asdict(pack)}


@router.get("/refs/{name}")
def reference_thumbnail(name: str, context: Ctx) -> Response:
    path = reference_path(context.settings.data_dir, name)
    if path is None:
        raise HTTPException(404, "参考图不存在")
    output = BytesIO()
    try:
        with Image.open(path, formats=["JPEG"]) as source:
            image = ImageOps.exif_transpose(source).convert("RGB")
            image.thumbnail((480, 480), Image.Resampling.LANCZOS)
            image.save(output, "JPEG", quality=88)
    except (OSError, Image.DecompressionBombError) as exc:
        raise HTTPException(404, "参考图无法读取") from exc
    return Response(output.getvalue(), media_type="image/jpeg", headers=_PRIVATE_IMAGE)


@router.get("/picture/{key}")
def generated_picture(key: str, context: Ctx, thumbnail: bool = False) -> Response:
    try:
        path = picture_path(context.settings.data_dir, key)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    if path.resolve() != context.settings.data_dir.resolve() / "media" / "companion-pictures" / key:
        raise HTTPException(404, "图片不存在")
    try:
        with Image.open(path, formats=["JPEG", "PNG", "WEBP", "GIF"]) as image:
            mime = Image.MIME[image.format]
            if thumbnail:
                image = ImageOps.exif_transpose(image).convert("RGBA")
                image.thumbnail((480, 480), Image.Resampling.LANCZOS)
                output = BytesIO()
                image.save(output, "WEBP", quality=84)
                return Response(output.getvalue(), media_type="image/webp", headers=_PRIVATE_IMAGE)
    except (OSError, Image.DecompressionBombError) as exc:
        raise HTTPException(404, "图片不存在或无法读取") from exc
    return FileResponse(path, media_type=mime, headers=_PRIVATE_IMAGE)
