"""配置管理接口 —— 后台图形界面的后端。

设计要点：**前端不写死任何字段**。它拿到的是一份 schema（分区 + 字段 + 类型 +
取值范围），照着自动渲染表单。以后加设置项只改 `app/config.py` 的 `CONFIG_SECTIONS`，
不用碰一行 JavaScript。

密钥永远不回显明文：GET 只给掩码，PUT 时空值表示「不修改」。
"""

from __future__ import annotations

import asyncio

import json
from typing import Any, Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.admin.api import Ctx
from app.config import (
    CONFIG_FIELDS,
    CONFIG_SECTIONS,
    LLMSlot,
    LLMSlotName,
)
from app.core.logging import get_logger
from app.llm.client import LLMClient, LLMError

log = get_logger("admin.config")

router = APIRouter(prefix="/api/config", tags=["config"])


class SaveConfigIn(BaseModel):
    values: dict[str, Any]


class TestSlotIn(BaseModel):
    """用界面里**尚未保存**的值做连通性测试，测试通过再保存。"""

    slot: str
    base_url: str = ""
    api_key: str = ""
    model: str = ""
    temperature: float = 0.7
    max_tokens: int = 256


class ResetIn(BaseModel):
    keys: list[str] | None = None


# --------------------------------------------------------------------- 读取


@router.get("")
async def get_config(context: Ctx) -> dict[str, Any]:
    """返回 schema + 当前值 + 哪些项被后台改过。"""
    settings = context.settings
    overridden = set(context.config_store.overridden_keys())

    sections: list[dict[str, Any]] = []
    for section in CONFIG_SECTIONS:
        fields = []
        for field in section.fields:
            if settings.companion_enabled and field.key in {
                "proactive_cooldown_min", "proactive_max_unanswered", "proactive_idle_minutes",
                "proactive_tick_minutes",
            }:
                continue  # 旧概率链参数不再参与角色自主联系，避免页面提供无效调节。
            fields.append(
                {
                    "key": field.key,
                    "label": field.label,
                    "type": field.type,
                    "hint": field.hint,
                    "secret": field.secret,
                    "restart": field.restart,
                    "options": [{"value": value, "label": label} for value, label in field.options],
                    "minimum": field.minimum,
                    "maximum": field.maximum,
                    # 密钥只给「有没有配」，绝不把明文送到浏览器
                    "value": "" if field.secret else settings.current_value(field.key),
                    "overridden": field.key in overridden,
                    "hasValue": bool(getattr(settings, field.key, "")),
                }
            )
        sections.append(
            {
                "key": section.key,
                "title": section.title,
                "description": section.description,
                "fields": fields,
            }
        )

    return {
        "sections": sections,
        "restartRequired": list(settings.restart_required_keys),
        "overriddenCount": len(overridden),
        "configPath": str(settings.data_dir / "mutsumi.db"),
    }


@router.get("/check")
async def check_config(context: Ctx) -> dict[str, Any]:
    """「新手引导」用的体检：还差什么才能跑起来。"""
    items = [
        {
            "key": "chat",
            "label": "角色模型 API Key",
            "ok": context.models.is_available("chat"),
            "hint": "没有它机器人不会回复。",
            "section": "models",
        },
        {
            "key": "whitelist",
            "label": "本人 QQ 私聊",
            # 名单已经落库，所以这里查的是 contacts 而不是配置里的那串号码
            "ok": context.access.owner() is not None,
            "hint": "在「开始使用」中填写自己的 QQ 号，保存后重启。",
            "section": "qq",
        },
        {
            "key": "vision",
            "label": "识图模型 API Key",
            "ok": context.models.is_available("vision"),
            "hint": "可选。不配的话发图片她只看到占位符。",
            "section": "models",
        },
        {
            "key": "summarize",
            "label": "记忆归纳模型 API Key",
            "ok": context.models.is_available("summarize"),
            "hint": "可选。不配的话长期记忆不会自动增长。",
            "section": "models",
        },
        {
            "key": "embedding",
            "label": "向量化模型 API Key",
            "ok": context.models.is_available("embedding"),
            "hint": "可选。不配也能跑，但记忆召回会差一些。",
            "section": "models",
        },
        {
            "key": "onebot",
            "label": "NapCat 已连接" if context.settings.qq_channel_enabled else "QQ 收发已关闭",
            "ok": not context.settings.qq_channel_enabled or context.client.connected,
            "hint": "去「QQ 连接」页启动 NapCat 并扫码登录。" if context.settings.qq_channel_enabled else "可在首页重新开启。",
            "section": "qq",
        },
    ]
    required = [item for item in items if item["key"] in ("chat", "whitelist", "onebot")]
    return {
        "items": items,
        "ready": all(item["ok"] for item in required),
        "requiredReady": sum(1 for item in required if item["ok"]),
        "requiredTotal": len(required),
    }


# --------------------------------------------------------------------- 保存


@router.put("")
async def save_config(context: Ctx, payload: SaveConfigIn) -> dict[str, Any]:
    """保存配置。**就地改写 Settings 实例**，所以大部分项立即生效。"""
    if not payload.values:
        raise HTTPException(status_code=400, detail="没有要保存的配置")

    if "allowed_users" in payload.values:
        raw = payload.values["allowed_users"]
        numbers = raw if isinstance(raw, list) else str(raw).strip().split(",")
        if len(numbers) != 1 or not str(numbers[0]).strip().isascii() or not str(numbers[0]).strip().isdigit() or int(numbers[0]) <= 0:
            raise HTTPException(status_code=400, detail="请填写本人的一个 QQ 号")
        from app.private_owner import binding
        pin = binding(context.settings.data_dir)
        if pin and int(numbers[0]) != pin["peer_id"]:
            raise HTTPException(status_code=409, detail="此数据目录已绑定现有私人记忆，不能改绑其他账号")
    if "proactive_schedule_times" in payload.values:
        raw = str(payload.values["proactive_schedule_times"]).strip()
        items = raw.replace("，", ",").split(",") if raw else []
        parsed = [context._parse_schedule_times(item) for item in items]
        if any(not times for times in parsed):
            raise HTTPException(status_code=422, detail="定时会话请填写有效的 24 小时时间，多个时间用逗号分隔")
        payload.values["proactive_schedule_times"] = ",".join(sorted(set().union(*parsed)))
    cadence_keys = ("resource_game_mode", "game_screen_frequency", "screen_capture_enabled", "screen_watch_enabled")
    before_game = tuple(getattr(context.settings, key) for key in cadence_keys)
    watch = getattr(context, "watch", None)
    previous = watch.config() if watch else None
    applied, rejected = context.settings.apply_config(payload.values)
    if watch:
        watch.reconfigure(previous)
    if before_game != tuple(getattr(context.settings, key) for key in cadence_keys):
        context.reset_game_schedule()
    if applied:
        context.config_store.save({key: context.settings.current_value(key) for key in applied})

    # 「允许的 QQ 号 / 群号」不是运行期的门，真正的名单在 contacts 里。
    # 早先只管 Settings，界面提示「会被自动加进接入控制」——保存后名单里却没有人，
    # 对方发消息依旧被静默忽略。这里把新增的号码补进去（只增不删：
    # 名单里删掉的人不该因为这里还留着号就被重新加回来）。
    contacts_added: list[str] = []
    if {"allowed_users", "allowed_groups"} & set(applied):
        result = context.contacts.import_legacy_whitelist(
            list(context.settings.allowed_users),
            [],
            force=True,
        )
        contacts_added = result.get("added", [])

    # 主动消息的检定周期存在调度器的 JobSpec 里，只在 build() 时读过一次。
    # 保存后不重排的话，界面显示改了、实际还按旧周期跑（这正是「静默不生效」）。
    intervals = {"life_tick_minutes": ("life_advance", 60),
                 "backup_interval_minutes": ("backup", 60)}
    for key, (job, scale) in intervals.items():
        if key in applied:
            context.memory.scheduler.update_interval(job, max(60, float(getattr(context.settings, key)) * scale))
    if any(key.startswith("embedding_") for key in applied):
        for stack in context.memory.all_world_stacks():
            stack.retriever._query_cache.clear()

    if ({"bili_pc_fallback", "omni_shares_enabled"}.intersection(applied)
            and not (context.settings.bili_pc_fallback and context.settings.omni_shares_enabled)):
        fallback = getattr(getattr(context.pipeline, "shared_media", None), "bili_bridge", None)
        if fallback:
            fallback.cancel()
    capture_keys = {"game_screen_frequency", "resource_game_mode", "screen_watch_enabled", "screen_capture_enabled",
                    "media_invited_enabled", "media_listen_enabled", "omni_shares_enabled"}
    bridge = getattr(getattr(context, "screen", None), "remote_bridge", None)
    if capture_keys.intersection(applied) and bridge is not None:
        bridge.invalidate()
    await _sync_models(context, applied)

    restart = [key for key in applied if CONFIG_FIELDS[key].restart]
    log.info(
        "后台更新配置 %d 项（其中 %d 项需重启，新增联系人 %d 个）",
        len(applied),
        len(restart),
        len(contacts_added),
    )

    return {
        "ok": not rejected,
        "applied": applied,
        "rejected": rejected,
        "restartRequired": restart,
        "contactsAdded": contacts_added,
        "message": _save_message(applied, rejected, restart, contacts_added),
    }


def _save_message(
    applied: list[str],
    rejected: dict[str, str],
    restart: list[str],
    contacts_added: list[str] | None = None,
) -> str:
    if rejected:
        return "；".join(f"{key}: {reason}" for key, reason in rejected.items())
    extra = f"，新增 {len(contacts_added)} 个接入对象" if contacts_added else ""
    if restart:
        return f"已保存 {len(applied)} 项{extra}。其中 {len(restart)} 项需要重启进程才生效。"
    return f"已保存 {len(applied)} 项{extra}，立即生效。"


async def _sync_models(context, applied):
    mode_keys = {"voice_cloud_only", "resource_game_mode", "companion_watch_enabled", "companion_watch_activity"}
    if (mode_keys | {"asr_enabled", "tts_enabled", "companion_watch_video_voice", "companion_watch_autoplay"}) & set(applied):
        from app.companion.modes import activity, game_budget, video_voice
        game = game_budget(context.settings)
        if hasattr(context.tts, "interrupt_video"):
            context.tts.interrupt_video()
        if not context.settings.cloud_brain_mode and hasattr(context.tts, "maintain_video"):
            await context.tts.maintain_video(video_voice(context.settings))
        if getattr(context, "desktop", None) is not None:
            context.desktop.set_game_mode(game)
        if (game or context.settings.voice_cloud_only) and not context.settings.cloud_brain_mode:
            for name in (("_asr_task", "_tts_task") if game else ("_asr_task",)):
                warmup = getattr(context, name, None)
                if warmup and not warmup.done():
                    warmup.cancel()
                    await asyncio.gather(warmup, return_exceptions=True)
            if game and hasattr(context.tts, "cancel_warmup"):
                await context.tts.cancel_warmup()
        await context.release_resources(force=game)
        if activity(context.settings) == "video" and not context.settings.cloud_brain_mode:
            if video_voice(context.settings) and not hasattr(context.tts, "maintain_video"):
                context.tts.warm_in_background()
            if context.asr.available() and (not context._asr_task or context._asr_task.done()):
                context._asr_task = asyncio.create_task(context.asr.preload())

@router.post("/reset")
async def reset_config(context: Ctx, payload: ResetIn) -> dict[str, Any]:
    """清除后台覆盖，恢复成 .env / 代码默认值。"""
    fresh = type(context.settings)()
    keys = payload.keys or list(CONFIG_FIELDS)
    watch = getattr(context, "watch", None)
    previous = watch.config() if watch else None
    removed = context.config_store.clear(payload.keys)
    for key in keys:
        if key in CONFIG_FIELDS and not CONFIG_FIELDS[key].secret:
            setattr(context.settings, key, getattr(fresh, key, None))
    if watch:
        watch.reconfigure(previous)
    await _sync_models(context, keys)
    return {"ok": True, "removed": removed, "restartRequired": True}


@router.get("/export")
async def export_config(context: Ctx) -> dict[str, Any]:
    return {
        "ok": True,
        "config": context.settings.export_config(mask_secrets=True),
        "note": "密钥已掩码。要用它做迁移请直接拷贝 data/ 目录。",
    }


# ----------------------------------------------------------------- 连通性


@router.post("/test")
async def test_slot(context: Ctx, payload: TestSlotIn) -> dict[str, Any]:
    """用**尚未保存**的配置测一次连通性——测通了再保存，避免存进坏配置。"""
    if payload.slot not in ("chat", "vision", "summarize", "embedding"):
        raise HTTPException(status_code=400, detail="未知槽位")

    slot = LLMSlot(
        base_url=payload.base_url or context.models.slot(payload.slot).base_url,  # type: ignore[arg-type]
        api_key=payload.api_key or context.models.slot(payload.slot).api_key,  # type: ignore[arg-type]
        model=payload.model or context.models.slot(payload.slot).model,  # type: ignore[arg-type]
        temperature=payload.temperature,
        max_tokens=payload.max_tokens,
    )
    if not slot.configured:
        raise HTTPException(status_code=400, detail="接口地址 / 密钥 / 模型名都要填才能测试")

    client = LLMClient(timeout=40.0)
    try:
        if payload.slot == "embedding":
            vectors = await client.embed(slot, ["连通性测试"])
            return {"ok": bool(vectors), "dimensions": len(vectors[0]) if vectors else 0, "saved": False}
        result = await client.chat(slot, [{"role": "user", "content": "回复一个字：好"}], max_tokens=16)
        # saved=False 是给界面的明确提示：这里用的是**表单里的值**，并没有写进配置。
        # 早先界面只说「连通」，用户测完以为已经配好了，其实根本没保存。
        return {
            "ok": True,
            "model": result.model,
            "latencyMs": result.latency_ms,
            "sample": result.text[:60],
            "saved": False,
        }
    except LLMError as exc:
        return {"ok": False, "error": str(exc), "status": exc.status, "body": exc.body[:300]}
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    finally:
        await client.close()


_ = LLMSlotName


@router.get("/resources")
async def resource_status(context: Ctx) -> dict[str, Any]:
    return context.resource_status()


@router.post("/resources/release")
async def release_resources(context: Ctx) -> dict[str, Any]:
    if context._stopping:
        raise HTTPException(status_code=409, detail="正在停机")
    released = await context.release_resources(force=True)
    return {"ok": True, "released": released, **context.resource_status()}


class OpeningIn(BaseModel):
    preset: Literal["greenhouse", "practice", "custom", "none"]
    meeting: str = Field("", max_length=240)
    bond: str = Field("", max_length=400)
    affection: str = Field("", max_length=400)


def _opening_state(context):
    from app.onboarding import PRESETS, key
    from app.private_owner import owner as private_owner

    owner = private_owner(context.contacts, context.settings)
    if not owner:
        return {"status": "unbound", "presets": PRESETS}
    db = context.memory.db
    raw = db.get_meta(key(owner.world_id))
    if raw:
        return {"status": "saved", "preset": json.loads(raw)["preset"], "presets": PRESETS}
    old = db.scalar(
        "SELECT EXISTS(SELECT 1 FROM messages WHERE world_id=?) OR EXISTS(SELECT 1 FROM episodes WHERE world_id=?)",
        (owner.world_id, owner.world_id),
    )
    return {"status": "existing" if old else "available", "presets": PRESETS}


@router.get("/opening")
def opening(context: Ctx) -> dict[str, Any]:
    return _opening_state(context)


@router.put("/opening")
def save_opening(context: Ctx, payload: OpeningIn) -> dict[str, Any]:
    from app.onboarding import PRESETS, key
    from app.private_owner import owner as private_owner

    db = context.memory.db
    with db.write():
        owner = private_owner(context.contacts, context.settings)
        if not owner or _opening_state(context)["status"] != "available":
            raise HTTPException(409, "开场仅用于尚无会话的私人账号")
        fields = {field: getattr(payload, field).strip() for field in ("meeting", "bond", "affection")}
        if payload.preset == "custom" and not all(fields.values()):
            raise HTTPException(422, "请填写相识、熟悉和互有好感的缘由")
        if payload.preset != "custom":
            fields = {k: v for k, v in PRESETS.get(payload.preset, {}).items() if k != "label"}
        db.set_meta(key(owner.world_id), json.dumps({"preset": payload.preset, **fields}, ensure_ascii=False))
    return _opening_state(context)
