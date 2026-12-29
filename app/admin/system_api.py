"""系统接口：备份、镜像、定时任务、用量、一键迁移。"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from fastapi import APIRouter, BackgroundTasks, HTTPException, Query, Request
from pydantic import BaseModel

from app.admin.api import Ctx
from app.llm.registry import SLOT_NAMES

router = APIRouter(prefix="/api/system", tags=["system"])


class RestoreIn(BaseModel):
    name: str
    databaseOnly: bool = False


_RESTORE_HELP = "该服务未启用停机恢复。请先完整备份数据目录，再用项目启动器在同一档案上执行恢复。"


@router.post("/console")
async def open_log_console(context: Ctx) -> dict[str, Any]:
    from app.core.log_console import open_console

    try:
        return open_console(context.settings.data_dir)
    except OSError as exc:
        raise HTTPException(status_code=503, detail=f"日志窗口无法打开：{exc}") from exc


# --------------------------------------------------------------------- 备份


@router.get("/backups")
async def list_backups(context: Ctx, request: Request) -> dict[str, Any]:
    supported = callable(getattr(request.app.state, "request_restore", None))
    return {**context.memory.backup.overview(), "canRestore": supported,
            "restoreHint": "" if supported else _RESTORE_HELP}


@router.post("/backups")
async def create_backup(context: Ctx) -> dict[str, Any]:
    async with context.memory._backup_lock:
        path = await asyncio.to_thread(context.memory.backup.backup, reason="manual")
    return {"ok": True, "name": path.name, "sizeBytes": path.stat().st_size}


@router.post("/backups/restore")
async def restore_backup(context: Ctx, payload: RestoreIn, request: Request, background: BackgroundTasks) -> dict[str, Any]:
    # 只允许恢复自己备份目录里的文件，避免路径穿越
    safe_name = Path(payload.name).name
    target = context.memory.backup.backups_dir / safe_name
    if not target.exists():
        raise HTTPException(status_code=404, detail="备份文件不存在")
    # 备份目录里同时躺着人类可读的 .json 镜像；拿镜像「恢复」会把库覆盖成 JSON。
    # 界面上两行并排显示、按钮长得一样，所以这里必须硬拦一道。
    if not safe_name.endswith(".db.gz"):
        raise HTTPException(
            status_code=400,
            detail="只能恢复 .db.gz 数据库备份；.json 镜像不是数据库，不能用来恢复",
        )
    callback = getattr(request.app.state, "request_restore", None)
    if not callable(callback):
        raise HTTPException(status_code=409, detail=_RESTORE_HELP)
    try:
        check = await asyncio.to_thread(context.memory.backup.check_restore, target)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"恢复失败: {exc}") from exc
    if check["includesColdArchive"] and payload.databaseOnly:
        raise HTTPException(status_code=409, detail="备份配套文件已变化，请重新确认恢复范围")
    if not check["includesColdArchive"] and not payload.databaseOnly:
        raise HTTPException(status_code=409, detail="缺少备份配套文件，请确认仅恢复数据库")
    scope = "complete" if check["includesColdArchive"] else "database_only"
    if context._stopping:
        raise HTTPException(status_code=409, detail="应用正在停机，请稍后重试")
    background.add_task(callback, target, scope)
    return {"ok": True, "restarting": True, "note": "备份校验通过，正在安全停机、恢复并重新启动"}


@router.post("/mirror")
async def export_mirror(context: Ctx) -> dict[str, Any]:
    async with context.memory._mirror_lock:
        mirror, manifest = await asyncio.to_thread(context.memory.backup.export_mirror)
    return {"ok": True, "mirror": mirror.name, "manifest": manifest.name}


# ----------------------------------------------------------------- 定时任务


@router.get("/jobs")
async def list_jobs(context: Ctx) -> dict[str, Any]:
    return {"items": context.memory.scheduler.status()}


@router.post("/jobs/{name}/run")
async def run_job(context: Ctx, name: str) -> dict[str, Any]:
    try:
        state = await context.memory.scheduler.trigger(name)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {
        "ok": not state.last_error,
        "lastResult": state.last_result,
        "lastError": state.last_error,
    }


# --------------------------------------------------------------------- 用量


@router.get("/usage")
async def usage(
    context: Ctx,
    days: int = Query(default=1, ge=1, le=90),
) -> dict[str, Any]:
    del days  # 目前只统计当天；多天聚合等有了 metrics 表再说
    return {"today": context.models.usage.snapshot()}


# ------------------------------------------------------------------ 模型槽位


@router.get("/models")
async def models(context: Ctx) -> dict[str, Any]:
    return {
        "slots": context.models.describe(),
        "availability": context.model_availability(),
        "usage": context.models.usage.snapshot(),
        "note": "模型配置以网页保存的数据库设置为准，保存后立即生效；.env 为初始默认值。",
    }


@router.post("/models/test")
async def test_models(context: Ctx) -> dict[str, Any]:
    """逐个槽位做一次最小连通性测试。"""
    results: dict[str, Any] = {}
    for name in SLOT_NAMES:
        slot = context.models.slot(name)
        if not slot.configured:
            results[name] = {"ok": False, "error": "未配置 api_key / model"}
            continue
        try:
            if name == "embedding":
                vectors = await context.models.embed(["连通性测试"])
                results[name] = {"ok": bool(vectors), "dimensions": len(vectors[0]) if vectors else 0}
            else:
                result = await context.models.chat(
                    name, [{"role": "user", "content": "回复一个字：好"}], max_tokens=16
                )
                results[name] = {"ok": True, "model": result.model, "latencyMs": result.latency_ms}
        except Exception as exc:
            results[name] = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    return {"results": results}


# --------------------------------------------------------------------- 迁移


@router.get("/migration")
async def migration_info(context: Ctx) -> dict[str, Any]:
    """把「怎么搬到另一台机器」讲清楚——所有状态都在 data/ 里。"""
    data_dir = context.settings.data_dir.resolve()
    return {
        "dataDir": str(data_dir),
        "files": [
            {"path": "mutsumi.db", "what": "全部记忆（迁移的核心）"},
            {"path": "backups/", "what": "自动备份与 JSON 镜像"},
            {"path": "archives/", "what": "往期聊天原文冷库，必须与数据库一起迁移"},
            {"path": "routine_schedule.json", "what": "网页编辑的自定义作息"},
            {"path": "stickers/", "what": "表情包"},
            {"path": "media/", "what": "图片缓存"},
            {"path": "logs/", "what": "日志（可丢）"},
        ],
        "steps": [
            "1. 停掉机器人",
            "2. 整个 data/ 目录拷到新机器",
            "3. 新机器上装好 Python 依赖（scripts/setup.ps1）",
            "4. 把 .env 拷过去（或在 .env.example 基础上重填）",
            "5. 新机器上登录 NapCat，启动机器人",
        ],
        "note": "桌宠记忆导入（bridge）依赖 Windows DPAPI，必须在桌宠所在机器上执行。",
    }


@router.post("/shutdown")
async def shutdown(request: Request, background: BackgroundTasks, context: Ctx) -> dict[str, Any]:
    callback = getattr(request.app.state, "request_exit", None)
    if callback is None:
        raise HTTPException(status_code=409, detail="当前启动方式未提供安全退出入口，请正常关闭启动窗口")
    if context._stopping:
        return {"ok": True, "message": "正在保存并退出"}
    background.add_task(callback)
    return {"ok": True, "message": "正在保存并退出"}
