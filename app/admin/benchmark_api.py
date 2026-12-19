"""检索效能：最近若干轮的耗时/注入包数/tokens。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Query

from app.admin.api import Ctx

router = APIRouter(prefix="/api/memory/benchmark", tags=["benchmark"])


@router.get("")
async def recent(context: Ctx, limit: int = Query(default=30, ge=1, le=200)) -> dict[str, Any]:
    db = context.memory.db
    rows = db.query(
        "SELECT created_at, recall_ms, packets_injected, read_width, prompt_tokens,"
        " completion_tokens, total_ms FROM benchmark_logs ORDER BY id DESC LIMIT ?",
        (limit,),
    )
    total = int(db.scalar("SELECT COUNT(*) FROM benchmark_logs", default=0) or 0)
    averages = db.query_one(
        "SELECT AVG(recall_ms) AS recall, AVG(total_ms) AS total,"
        " AVG(packets_injected) AS packets, AVG(prompt_tokens) AS prompt,"
        " AVG(completion_tokens) AS completion FROM benchmark_logs"
    )
    return {
        "total": total,
        "averages": {
            "recallMs": round(float(averages["recall"] or 0), 1),
            "totalMs": round(float(averages["total"] or 0), 1),
            "packets": round(float(averages["packets"] or 0), 2),
            "promptTokens": round(float(averages["prompt"] or 0)),
            "completionTokens": round(float(averages["completion"] or 0)),
        },
        "items": [dict(row) for row in rows],
    }
