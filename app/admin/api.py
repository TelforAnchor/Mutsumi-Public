"""后台管理 HTTP 接口。

Phase 1 只提供：健康检查、运行状态、数据透视日志、以及一条测试发送。
Phase 4 会在此基础上扩展出完整的记忆/人设/模型/备份管理接口。
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Request, status

from app.core.logging import perspective
from app.qq.sender import Recipient
from app.services import AppContext, active

# 本机来源的几种写法。`testclient`/`testserver` 是 Starlette TestClient 用的假主机名，
# 真实进程里不可能出现，放进来只是为了让测试不必每个都改 base_url。
_LOOPBACK_HOSTS = {"127.0.0.1", "::1", "localhost", "testclient", "testserver"}


def _is_loopback(host: str | None) -> bool:
    if not host:
        return False
    name = host.split(":")[0].strip("[]").lower()
    return name in _LOOPBACK_HOSTS or name.startswith("127.")


def get_context() -> AppContext:
    context = active()
    if context is None:
        raise HTTPException(status_code=503, detail="应用尚未启动")
    return context


def require_admin(
    context: Annotated[AppContext, Depends(get_context)],
    request: Request,
    authorization: Annotated[str | None, Header()] = None,
    x_admin_token: Annotated[str | None, Header()] = None,
) -> AppContext:
    """Token 鉴权。未配置 token 时**只允许本机访问**。

    空 token 直接放行等于没有鉴权：只要把监听地址改成 `0.0.0.0`（或利用 DNS rebinding
    让浏览器把恶意域名解析到 127.0.0.1），任何网页都能删联系人、恢复备份、停 NapCat。
    所以没配 token 时要求「连接来自回环」且「Host 也是本机」——后者正是挡 rebinding 的那一条。
    """
    expected = context.settings.admin_token
    if not expected:
        client_host = request.client.host if request.client else ""
        host_header = request.headers.get("host", "")
        if not _is_loopback(client_host) or not _is_loopback(host_header):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="未配置管理令牌时只接受本机访问。请设置 admin_token，或只监听 127.0.0.1。",
            )
        return _single_context(context, request)
    provided = x_admin_token or ""
    if not provided and authorization:
        provided = authorization.replace("Bearer ", "").strip()
    if provided != expected:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="管理令牌无效")
    return _single_context(context, request)


def _single_context(context, request):
    world = request.query_params.get("world")
    if world and world != context.memory.world_id:
        raise HTTPException(status_code=400, detail="当前私人伴侣不支持切换记忆")
    return context


router = APIRouter(prefix="/api", tags=["admin"])
Ctx = Annotated[AppContext, Depends(require_admin)]


def register_admin_routes(app: FastAPI) -> None:
    from app.admin.audit_api import router as audit_router
    from app.admin.feedback_api import router as feedback_router
    from app.admin.image_gen_api import router as image_gen_router
    from app.admin.main_arcs_api import router as main_arcs_router
    from app.admin.moments_api import router as moments_router
    from app.admin.watch_api import router as watch_router

    app.include_router(router)
    from app.admin.desk_api import router as desk_router
    app.include_router(desk_router)
    app.include_router(watch_router)
    app.include_router(image_gen_router)
    app.include_router(moments_router)
    app.include_router(main_arcs_router)
    app.include_router(feedback_router)
    app.include_router(audit_router)


@router.get("/status")
async def get_status(context: Ctx) -> dict[str, Any]:
    return context.status()


@router.get("/perspective/recent")
async def perspective_recent(context: Ctx, limit: int = 50) -> dict[str, Any]:
    return {"items": perspective().recent(max(1, min(limit, 400)))}


@router.get("/perspective/path")
async def perspective_path(context: Ctx) -> dict[str, Any]:
    path = perspective().path
    return {"path": str(path), "exists": path.exists(), "sizeBytes": path.stat().st_size if path.exists() else 0}


@router.post("/test/send")
async def test_send(context: Ctx, payload: dict[str, Any]) -> dict[str, Any]:
    """手动发一条消息，用于联调。"""
    user_id = int(payload.get("userId") or 0)
    text = str(payload.get("text") or "").strip()
    group_id = payload.get("groupId")
    if not user_id or not text:
        raise HTTPException(status_code=400, detail="需要 userId 与 text")
    recipient = Recipient(user_id=user_id, group_id=int(group_id) if group_id else None)
    from app.admin.proactive_api import _stack_for
    from app.companion.expression import express

    conversation = f"group:{int(group_id)}" if group_id else f"private:{user_id}"
    stack = _stack_for(context, conversation)
    reply = await express(persona=context.persona, stack=stack, conversation=conversation,
                           now=context.clock.now(), material=text)
    if reply.is_pass:
        return {"ok": False, "reason": "她选择不表达这段素材"}
    from app.companion.delivery import send as deliver

    delivery = await deliver(sender=context.sender, recipient=recipient, reply=reply, stack=stack,
                             settings=context.settings, now=context.clock.now(), tts=getattr(context, "tts", None))
    final = "\n".join(delivery.delivered)
    ok = delivery.status == "confirmed"
    if ok:
        stack.record_message(conversation, "assistant", final, meta={"source": "manual_material", **delivery.metadata()})
    return {"ok": ok, "text": final}


@router.post("/onebot/call")
async def onebot_call(context: Ctx, payload: dict[str, Any]) -> dict[str, Any]:
    """透传一次 OneBot API 调用，调试用。"""
    action = str(payload.get("action") or "").strip()
    if not action:
        raise HTTPException(status_code=400, detail="需要 action")
    if not action.startswith(("get_", "can_")):
        raise HTTPException(status_code=400, detail="此诊断入口仅允许读取；消息素材请通过角色表达入口提交")
    try:
        data = await context.client.call(action, payload.get("params") or {}, timeout=10.0, retries=0)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return {"ok": True, "data": data}
