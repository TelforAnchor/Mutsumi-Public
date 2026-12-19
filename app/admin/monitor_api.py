"""运行监测接口：有效运行时长与摘要。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from app import health, monitor
from app.admin.api import Ctx

router = APIRouter(prefix="/api/system/monitor", tags=["monitor"])


@router.get("")
async def monitor_summary(context: Ctx) -> dict[str, Any]:
    return monitor.summary(context.memory.db)


@router.get("/health")
async def health_checks(context: Ctx) -> dict[str, Any]:
    """逐项检查真实运行证据，而不是只看配置开关。"""
    return health.collect(context)
