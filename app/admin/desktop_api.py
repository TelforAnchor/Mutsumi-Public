"""桌宠控制：沿用后台鉴权，只接受已登记的服装、动作和设置。"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.admin.api import Ctx
from app.desktop.catalog import catalog, model_root, normalize
from app.desktop.manager import manager
from app.desktop.reactions import EMOTIONS

router = APIRouter(prefix="/api/desktop", tags=["desktop"])


class SettingsIn(BaseModel):
    values: dict[str, Any]


class CommandIn(BaseModel):
    action: str
    group: str = ""
    index: int = Field(default=0, ge=0)
    name: str = ""
    emotion: str = "calm"


def _status(context) -> dict[str, Any]:
    state = manager(context).status()
    bridge = getattr(context, "desktop_bridge", None)
    state["reactionLink"] = bridge.info() if bridge else {"targets": [], "selected": "", "label": "暂无可关联的私聊"}
    return state


@router.get("")
async def status(context: Ctx) -> dict[str, Any]:
    return _status(context)


@router.put("")
async def configure(context: Ctx, payload: SettingsIn) -> dict[str, Any]:
    if context._stopping:
        raise HTTPException(status_code=409, detail="正在停机")
    pet = manager(context)
    bridge = getattr(context, "desktop_bridge", None)
    contact = payload.values.get("reaction_contact")
    if contact and bridge and (not isinstance(contact, str) or contact not in {item["value"] for item in bridge.targets()}):
        raise HTTPException(status_code=400, detail="关联私聊不存在或未启用")
    try:
        config = normalize(payload.values, pet.config)
        if "models_dir" in payload.values:
            catalog.cache_clear()
        available = catalog(model_root(config, pet.data_dir))
        if config["models_dir"] and "models_dir" in payload.values and not available:
            raise ValueError("此目录没有可读的 .model3.json 文件")
        complete = {item["id"] for item in available if not item["missing"]}
        if "model" in payload.values and config["model"] not in complete:
            raise ValueError("当前目录没有这套完整模型")
        if "models_dir" in payload.values and config["models_dir"] != pet.config["models_dir"]:
            await pet.stop()
        pet.update(payload.values)
    except (ValueError, TypeError, OverflowError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if pet.config["enabled"]:
        if not pet.status()["running"]:
            pet.start()
    else:
        await pet.stop()
    if bridge:
        bridge.sync()
    return _status(context)


@router.post("/command")
async def command(context: Ctx, payload: CommandIn) -> dict[str, Any]:
    if context._stopping:
        raise HTTPException(status_code=409, detail="正在停机")
    pet = manager(context)
    if payload.action == "start":
        pet.update({"enabled": True, "visible": True})
        pet.start()
        bridge = getattr(context, "desktop_bridge", None)
        if bridge:
            bridge.sync()
    elif payload.action == "stop":
        pet.update({"enabled": False})
        await pet.stop()
    elif payload.action in {"show", "hide", "controls", "reset", "stop_motion"}:
        if payload.action == "show" and not pet.status()["running"]:
            pet.start()
        pet.command(payload.action)
    elif payload.action == "preview":
        if payload.emotion not in EMOTIONS:
            raise HTTPException(status_code=400, detail="不支持的情绪")
        if not pet.command("react", packet={"kind": "preview", "emotion": payload.emotion, "gesture": ""}):
            raise HTTPException(status_code=409, detail="请先启动桌宠")
    elif payload.action in {"motion", "expression"}:
        item = next((m for m in pet.models() if m["id"] == pet.config["model"]), None)
        if not item or (payload.action == "motion" and not any(m["group"] == payload.group and m["index"] == payload.index for m in item["motions"])):
            raise HTTPException(status_code=400, detail="当前服装没有这项动作")
        if payload.action == "expression" and payload.name not in ["", *item["expressions"]]:
            raise HTTPException(status_code=400, detail="当前服装没有这项表情")
        if not pet.command(payload.action, group=payload.group, index=payload.index, name=payload.name):
            raise HTTPException(status_code=409, detail="桌宠尚未启动")
    else:
        raise HTTPException(status_code=400, detail="不支持的桌宠命令")
    return _status(context)
