"""识图接口。"""

from __future__ import annotations

import base64
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.admin.api import Ctx
from app.qq.models import ImageRef
from app.vision.recognize import VisionResult

router = APIRouter(prefix="/api/vision", tags=["vision"])

# 只接受很小的内联图片，避免被当成图床
MAX_INLINE_BYTES = 6 * 1024 * 1024


class DescribeIn(BaseModel):
    imageBase64: str = Field(min_length=16, description="图片的 base64（可带 data URI 前缀）")


@router.get("/status")
async def status(context: Ctx) -> dict[str, Any]:
    return context.vision.snapshot()


@router.post("/describe")
async def describe(context: Ctx, payload: DescribeIn) -> dict[str, Any]:
    """内联图片识别，用于调试（不会写进记忆）。"""
    raw = payload.imageBase64
    if "," in raw[:64] and raw.lstrip().startswith("data:"):
        raw = raw.split(",", 1)[1]
    try:
        data = base64.b64decode(raw, validate=True)
    except (ValueError, TypeError) as exc:
        raise HTTPException(status_code=400, detail="base64 无法解码") from exc

    if len(data) > MAX_INLINE_BYTES:
        raise HTTPException(status_code=413, detail="图片过大")
    if not context.models.is_available("vision"):
        raise HTTPException(status_code=400, detail="vision 槽位未配置")

    result = await context.vision._describe_bytes(data)  # noqa: SLF001 - 调试入口直接用内部方法
    return {"ok": result.ok, **result.to_dict()}


@router.post("/describe-url")
async def describe_url(context: Ctx, payload: dict[str, Any]) -> dict[str, Any]:
    url = str(payload.get("url") or "").strip()
    if not url.startswith(("http://", "https://")):
        raise HTTPException(status_code=400, detail="需要 http(s) URL")
    if not context.models.is_available("vision"):
        raise HTTPException(status_code=400, detail="vision 槽位未配置")

    result: VisionResult = await context.vision.describe_image(ImageRef(url=url))
    return {"ok": result.ok, "error": result.error, "fromCache": result.from_cache, **result.to_dict()}


@router.post("/cache/clear")
async def clear_cache(context: Ctx) -> dict[str, Any]:
    removed = 0
    for path in context.media_cache.directory.glob("*.vision.json"):
        try:
            path.unlink()
            removed += 1
        except OSError:
            continue
    return {"ok": True, "removed": removed, "cache": context.vision.snapshot()}


@router.post("/cache/prune")
async def prune_cache(context: Ctx, keepMb: int = 256) -> dict[str, Any]:
    removed = context.media_cache.cleanup(keep_mb=max(16, keepMb))
    return {"ok": True, "removed": removed}
