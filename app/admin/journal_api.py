"""Browse the companion's existing evidence and test a public share in isolation."""

import json
from pathlib import Path
from typing import Literal

import httpx
from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import Response
from pydantic import BaseModel, Field

from app.admin.api import Ctx
from app.companion.reading_records import READING_MATCH, normalize_reading_record, reading_display_fields
from app.qq.shares import MediaUnavailable, Share, media_links

router = APIRouter(prefix="/api/journal", tags=["journal"])


@router.get("/records")
def records(context: Ctx, kind: Literal["media", "readings", "practice", "screenshots"], q: str = Query("", max_length=120),
            offset: int = Query(0, ge=0), limit: int = Query(15, ge=1, le=50)):
    world = context.memory.world_id
    if kind == "media":
        sql = """SELECT rowid AS id, content, page FROM shared_media_notes
                 WHERE world=? AND instr(lower(json_extract(content,'$.title')), lower(?))>0 ORDER BY rowid DESC"""
    elif kind == "screenshots":
        sql = """SELECT s.id,s.at,s.content FROM screenshot_studies s JOIN screenshot_originals o ON o.id=s.original_id
                 WHERE o.world=? AND instr(lower(s.title || s.content),lower(?))>0 ORDER BY s.id DESC"""
    elif kind == "readings":
        sql = f"""SELECT id, query, content, at FROM companion_readings
                  WHERE world_id=? AND {READING_MATCH} ORDER BY id DESC"""
    else:
        sql = """SELECT id, at, kind, note, details_json FROM life_events
                 WHERE kind IN ('practice_started','practice_finished') AND json_extract(details_json,'$.world_id')=?
                 AND instr(lower(note || details_json),lower(?))>0 ORDER BY id DESC"""
    rows = context.memory.db.query(sql + " LIMIT ? OFFSET ?", (world, q.strip(), limit + 1, offset))
    items = []
    for row in rows[:limit]:
        item = dict(row)
        key = "details_json" if kind == "practice" else "content"
        item["record"] = json.loads(item.pop(key))
        if kind == "readings":
            item.update(reading_display_fields(normalize_reading_record(row, content=item["record"])))
        items.append(item)
    return {"items": items, "more": len(rows) > limit}


@router.get("/screenshots/{study_id}/original")
def screenshot_original(study_id: int, context: Ctx):
    row = context.memory.db.query_one("""SELECT o.data,o.mime FROM screenshot_studies s
        JOIN screenshot_originals o ON o.id=s.original_id WHERE o.world=? AND s.id=?""",
        (context.memory.world_id,study_id))
    if not row:
        raise HTTPException(404, "没有找到精读原图")
    return Response(content=row["data"], media_type=row["mime"],
                    headers={"Cache-Control":"private, no-store","X-Content-Type-Options":"nosniff"})


@router.get("/validation")
def validation(context: Ctx):
    report = Path(__file__).resolve().parents[2] / "var" / "omni-share-validation.json"
    return json.loads(report.read_text(encoding="utf-8")) if report.is_file() else {"samples": []}


class MediaTrial(BaseModel):
    url: str = Field(min_length=1, max_length=2000)
    focus: str = Field("", max_length=180)


@router.post("/trial")
async def trial(body: MediaTrial, context: Ctx):
    urls = media_links(body.url)
    if len(urls) != 1:
        raise HTTPException(422, "每次测试请粘贴一条 QQ 音乐、网易云音乐或哔哩哔哩的公开链接")
    if not context.settings.omni_shares_enabled:
        raise HTTPException(422, "音乐与视频的 Omni 识别已关闭，请先在设置中开启")
    try:
        return await context.pipeline.shared_media.observe(Share("page", page=urls[0]), None, body.focus,
                                                           retain_original=False)
    except MediaUnavailable as exc:
        raise HTTPException(422, str(exc)) from exc
    except (TimeoutError, httpx.TimeoutException) as exc:
        raise HTTPException(504, "影音处理超时，本次未能完成识别") from exc
    except (ValueError, RuntimeError, OSError, httpx.HTTPError) as exc:
        raise HTTPException(422, "已开始处理媒体，但未取得可靠的识别结果。请检查模型设置、指定时间和运行日志。") from exc
