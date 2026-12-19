"""私人伴侣接入状态。旧版名单、分区管理不再提供。"""
from fastapi import APIRouter

from app.admin.api import Ctx

router = APIRouter(prefix="/api/access", tags=["access"])


@router.get("/contacts")
async def list_contacts(context: Ctx):
    partner = context.access.owner()
    return {"items": [partner.to_dict()] if partner else [], "total": int(partner is not None)}


@router.get("/worlds")
async def list_worlds(context: Ctx):
    return {"items": [{"world_id": context.memory.world_id, "name": "私人记忆"}], "total": 1}


@router.get("/status")
async def status(context: Ctx):
    return context.access.snapshot()
