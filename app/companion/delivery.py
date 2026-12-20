"""角色的渠道意图只在交付成功后成为共同经历。所有角色发送入口共用。"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import shutil
import tempfile
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.companion.state import contact_scene, message_scene
from app.companion.modes import game_budget
from app.desktop.reactions import LABELS, reply_signal
from app.llm.finalize import voice_script
from app.llm.output import normalize_reply
from app.llm.protocol import RECORDING_ACTION, voice_action
from app.qq.models import Segment, image_segment, text_segment
from app.qq.sender import Sender, sanitize_outgoing
from app.tts import TTSService
from app.voice_policy import VoicePreferences
from clients.sync.pictures import picture_path


@dataclass
class Delivery:
    requested: str
    actual: str = ""
    status: str = "failed"
    delivered: list[str] = field(default_factory=list)
    fallback_reason: str = ""
    selection_reason: str = ""
    scene: str = "remote"
    action: str = ""
    audio: bytes = field(default=b"", repr=False)
    tts_ms: int = 0
    picture_key: str = ""
    visual: dict = field(default_factory=dict)
    event_id: str = ""
    choice: Any = field(default=None, repr=False)

    def metadata(self) -> dict:
        return {"requested_channel": self.requested, "actual_channel": self.actual,
                "delivery_status": self.status, "fallback_reason": self.fallback_reason,
                "channel_reason": self.selection_reason, "delivered_bubbles": self.delivered,
                "scene": self.scene, "action": self.action,
                **({"visual": self.visual} if self.visual else {}),
                **({"event_id": self.event_id} if self.event_id else {}),
                **({"picture": self.picture_key, "picture_key": self.picture_key} if self.picture_key else {})}


def text_fallback(reply: Any) -> None:
    def strip(value: str) -> str:
        return re.sub(r'[（(][^）)]*[）)]', lambda m: "" if RECORDING_ACTION.search(m[0]) else m[0], value).strip()

    reply.text = strip(reply.text)
    reply.bubbles = [s for b in reply.bubbles if (s := strip(b))]
    if RECORDING_ACTION.search(reply.action):
        reply.action = ""
    # 本轮模型的记忆候选在执行前产生，失败时不能作为已发语音的依据。
    reply.memory_note = ""


def denies_voice(reply: Any) -> bool:
    body = "\n".join([reply.text, *reply.bubbles])
    if "语音" in body or "声音" in body:
        return any(word in body for word in ("发不了", "发不出", "不能发", "没法发", "不行", "还不行"))
    short = re.sub(r'[（(][^）)]*[）)]', '', reply.text).strip()
    return bool(re.fullmatch(r'(?:不行[，,\s]*)?(?:还是)?(?:发不了|发不出)[。.!！…]*', short))


@contextmanager
def _reply_metadata(sender: Any, reply: Any, scene: str, *,
                    voice_text: str = "", reading_id: int | None = None, result=None, visual=None):
    channels = getattr(sender, "companion_channels", None)
    reply_meta = getattr(channels, "reply_meta", None)
    if reply_meta is None:
        yield
        return

    signal = reply_signal(reply, reply.outgoing())
    metadata = {"scene": scene, "action": reply.action, "emotion": signal["emotion"], "gesture": signal["gesture"],
                "mood": LABELS.get(signal["emotion"], "平静")}
    if voice_text:
        metadata["voice_text"] = voice_text
    if reading_id is not None:
        metadata["reading_id"] = reading_id
    if visual:
        metadata["visual"] = visual
    token = reply_meta.set(metadata)
    try:
        yield
    finally:
        reply_meta.reset(token)
        if result is not None:
            result.event_id = metadata.get("_first_id", "")
            if visual and metadata.get("_picture"):
                result.picture_key = metadata["_picture"]


async def send(*, sender: Any, recipient: Any, reply: Any, stack: Any, settings: Any,
               now: Any, tts: Any = None, user_text: str = "", message_id: Any = "",
               reply_to: Any = None, preflight: Any = None, text_mode: str = "text",
               max_bubbles: int = 4, delay_mult: float = 1.0, prepare_only: bool = False,
               event: Any = None, reading_id: int | None = None, scene: str | None = None,
               progress: Delivery | None = None, ticket=None, proactive: bool = False, picture_key: str = "") -> Delivery:
    scene_context = getattr(getattr(sender, "companion_channels", None), "scene", None)
    recorded = scene or (scene_context.get() if scene_context is not None else None)
    if (proactive or recorded is None) and hasattr(stack, "role_snapshot"):
        live_scene = contact_scene(stack.role_snapshot(now), recipient.conversation_id)
        # A watch ticket routes to the shared app surface without changing physical presence.
        if (proactive and scene == "together" and getattr(ticket, "source", "") == "实时陪伴"
                and settings.companion_watch_enabled):
            live_scene = scene
        if proactive and scene is not None and live_scene != scene:
            return Delivery(reply.delivery_channel, status="cancelled", scene=live_scene)
        recorded = live_scene
    normalize_reply(reply)
    result = progress if progress is not None else Delivery(reply.delivery_channel)
    result.scene = message_scene(recorded)
    result.action = reply.action
    visuals = getattr(sender, "visuals", None)
    snapshot = None
    if (visuals and not prepare_only and result.scene == "together" and not reply.is_pass and not picture_key
            and getattr(reply, "scene_image", "") and not reply.wants_sticker):
        try:
            snapshot = visuals.scenes.capture(reply, stack, now)
        except Exception:
            logging.getLogger(__name__).exception("未能固定现场信息，本次只发送原消息")
    if visuals and not prepare_only and not reply.is_pass and not picture_key and getattr(reply, "wants_sticker", False):
        result.choice = visuals.select(tag=reply.send_sticker, intent=reply.sticker_intent, scene=result.scene,
                                       solo=not reply.outgoing(), proactive=proactive)
    try:
        from contextlib import AsyncExitStack
        async with AsyncExitStack() as exits:
            if proactive and result.scene == "together":
                route = getattr(getattr(sender, "companion_channels", None), "delivery_target", None)
                if route is not None:
                    exits.callback(route.reset, route.set("app"))
                elif isinstance(sender, Sender):
                    result.status = "cancelled"
                    return result
            await _send(result=result, sender=sender, recipient=recipient, reply=reply, stack=stack, settings=settings,
                        now=now, tts=tts, user_text=user_text, message_id=message_id, reply_to=reply_to,
                        preflight=preflight, text_mode=text_mode, max_bubbles=max_bubbles,
                        prepare_only=prepare_only, picture_key=picture_key, event=event, delay_mult=delay_mult, reading_id=reading_id, ticket=ticket, exits=exits)
    except asyncio.CancelledError:
        if result.delivered:
            result.status = "partial"
        raise
    if visuals and not prepare_only:
        try:
            if result.choice:
                status = result.status if result.choice.item else "skipped"
                visuals.record(result.choice, result.scene, status, event_id=result.event_id)
            elif result.status == "confirmed" and snapshot:
                visuals.scenes.submit(result.event_id, reply, stack, now, snapshot=snapshot)
        except Exception:
            logging.getLogger(__name__).exception("图像任务登记失败，保留已送达的消息")
    if ticket and ticket.reason and not result.delivered and result.status == "failed":
        result.status = "cancelled"
    if ticket and not prepare_only:
        label = {"confirmed":"已投递", "partial":"部分送达", "unknown":"待核对",
                 "failed":"未送达", "cancelled":"发送前取消"}.get(result.status)
        if label:
            ticket.coordinator.events.checkpoint(label)
    if not prepare_only and hasattr(stack, "role_snapshot"):
        from uuid import uuid4

        from app.life.receipts import record
        key = str(message_id or uuid4().hex)
        tone = {"sad": "安静一些", "worried": "语气稍紧", "annoyed": "语气稍紧", "happy": "轻快一些"}.get(reply.emotion, "") if result.status == "confirmed" and reply.affection_signal else ""
        record(stack.db, f"delivery:{recipient.conversation_id}:{key}:{result.status}", "delivery_" + result.status,
               stack.clock.now(), channel=result.actual if result.status == "confirmed" else "", tone=tone)
    return result


async def _send_sticker(result, sender, recipient, reply, bubbles, reading_id, reply_to, preflight, path):
    item = result.choice.item
    shown = result.scene == "together" and not reply.sticker_as_message
    caption = sanitize_outgoing("\n".join(bubbles)) if bubbles else ""
    visual = {"key": item["key"], "tag": item["tag"], "description": item["description"],
              "kind": "gesture" if shown else "sticker", "mode": result.choice.mode}
    segments = [text_segment(caption)] if caption else []
    segments.append(image_segment(path.as_uri()))
    if reply_to is not None:
        segments.insert(0, Segment("reply", {"id": str(reply_to)}))
    if preflight and not preflight():
        result.status = "cancelled"
        return result
    with _reply_metadata(sender, reply, result.scene, reading_id=reading_id, result=result, visual=visual):
        sent = await sender.send_segments(recipient, segments, typing=False)
    if not sent:
        status = getattr(sender, "delivery_status", "failed")
        result.status = status if status in ("cancelled", "unknown") else "failed"
        return result
    result.actual = "sticker"
    result.status = "confirmed"
    result.visual = visual
    result.picture_key = item["key"]
    label = "同处动作神态示意" if shown else "发送表情包"
    note = f"〔{label}：{item['description']}〕"
    result.delivered.append((caption + "\n" + note).strip())
    return result


async def _send_photo(sender, recipient, settings, picture_key, caption, reply_to, preflight):
    # HostedChannels accepts local images only under stickers_dir. Stage the same bytes briefly
    # there so its existing app hash and cloud QQ conversion both work, without indexing a sticker.
    original = picture_path(settings.data_dir, picture_key)
    settings.stickers_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=settings.stickers_dir, prefix=".photo-") as directory:
        staged = Path(directory) / picture_key
        await asyncio.to_thread(shutil.copyfile, original, staged)
        segments = [text_segment(caption), image_segment(staged.resolve().as_uri())]
        if reply_to is not None:
            segments.insert(0, Segment("reply", {"id": str(reply_to)}))
        if preflight and not preflight():
            return False
        return await sender.send_segments(recipient, segments, typing=False)


async def _send(*, result: Delivery, sender: Any, recipient: Any, reply: Any, stack: Any, settings: Any,
               now: Any, tts: Any = None, user_text: str = "", message_id: Any = "",
               reply_to: Any = None, preflight: Any = None, text_mode: str = "text",
               max_bubbles: int = 4, delay_mult: float = 1.0, prepare_only: bool = False,
               event: Any = None, reading_id: int | None = None, ticket=None, exits=None, picture_key: str = "") -> Delivery:
    pref = VoicePreferences(stack.db, getattr(stack, "world_id", "default"), recipient.conversation_id) if getattr(stack, "db", None) is not None else None
    if pref and user_text:
        pref.request(user_text, message_id, now)
    intended = reply.delivery_channel == "voice"
    habit = False
    if pref is not None and getattr(settings, "data_dir", None) is not None:
        from app.life.timeline import decision_notes
        from app.memory.adaptation import AdaptationStore
        habit = AdaptationStore.voice_requested(decision_notes(stack).get("habits", []),
                                                user_text or "\n".join(reply.outgoing_bubbles()))
    requested = intended or habit or bool(pref and pref.active_request(now))
    allowed = reply.delivery_channel != "text" or bool(pref and pref.active_request(now))
    result.requested = "voice" if requested and allowed else reply.delivery_channel
    result.selection_reason = ("user_request" if pref and pref.active_request(now) else
                               "role_choice" if intended else "habit" if habit else "ordinary_preference")
    chosen = allowed and bool(pref and pref.choose(reply, settings, now, habit_request=intended or habit))
    if game_budget(settings) or picture_key or (result.choice and result.choice.item) or denies_voice(reply):
        chosen = False
    if preflight and not preflight():
        result.status = "cancelled"
        return result
    audio = b""
    script = ""
    if chosen:
        try:
            script = voice_script(reply, full=True)
            if tts is None or not tts.enabled:
                result.fallback_reason = "voice_unavailable"
            elif not script or len(script) > 180:
                result.fallback_reason = "no_speech_or_too_long"
            elif not requested and isinstance(tts, TTSService) and not tts.port_open():
                tts.warm_in_background()
                result.fallback_reason = "warming"
            else:
                if event:
                    event("tts_start", reason=result.selection_reason)
                started = time.perf_counter()
                try:
                    synthesis = await tts.synthesize(script, emotion=reply.emotion)
                finally:
                    result.tts_ms = round((time.perf_counter() - started) * 1000)
                audio = synthesis.audio if synthesis.ok else b""
                if event:
                    event("tts_result", ok=bool(audio))
                if not audio:
                    result.fallback_reason = "synthesis_failed"
        except Exception:
            result.fallback_reason = "synthesis_error"
    elif requested:
        result.fallback_reason = "photo_caption" if picture_key else "text_preference_or_cooldown"
    if prepare_only:
        result.audio = b'' if game_budget(settings) else audio
        return result
    if ticket is not None:
        from app.companion.coordination import dispatch
        if not await exits.enter_async_context(dispatch(ticket)):
            result.status = "cancelled"
            return result
    if preflight and not preflight():
        result.status = "cancelled"
        return result
    if audio and not game_budget(settings):
        if event:
            event("delivery_start", channel="voice")
        voice_options = {"reply_to": reply_to}
        if isinstance(sender, Sender):
            voice_options["preflight"] = preflight
        with _reply_metadata(sender, reply, result.scene, voice_text=script, reading_id=reading_id, result=result):
            sent = await sender.send_voice(recipient, audio, **voice_options)
        if sent:
            result.actual, result.status = "voice", "confirmed"
            result.delivered.append(script)
            if pref:
                pref.delivered(now)
            return result
        if getattr(sender, "delivery_status", "") == "unknown":
            result.actual, result.status = "voice", "unknown"
            return result
        if getattr(sender, "delivery_status", "") == "cancelled":
            result.status = "cancelled"
            return result
        result.fallback_reason = "voice_send_failed"
    if intended or voice_action(reply):
        text_fallback(reply)
        result.action = reply.action
    if result.fallback_reason and requested:
        reply.memory_note = ""
    # 发送渠道由程序回执说明，禁止将发出语音的断言作为普通文字送出。
    claims = re.search(r"(?:语音.{0,5}(?:发出|发送成功)|我(?:已经)?(?:发了|发过去|发给你).{0,5}语音)", "\n".join(reply.outgoing_bubbles()))
    if claims:
        result.fallback_reason = "unconfirmed_voice_claim"
        return result
    bubbles = reply.outgoing_bubbles()
    if result.choice and result.choice.item:
        item = result.choice.item
        path = (settings.stickers_dir / item["file"]).resolve()
        try:
            valid = path.is_relative_to(settings.stickers_dir.resolve()) and (
                hashlib.sha256(await asyncio.to_thread(path.read_bytes)).hexdigest() == item["key"])
        except OSError:
            valid = False
        if valid and settings.sticker_enabled:
            return await _send_sticker(result, sender, recipient, reply, bubbles, reading_id, reply_to, preflight, path)
        result.choice.item = None
        result.choice.reason = "文件已变化或开关关闭"
    if not bubbles:
        if result.choice:
            result.status = "cancelled"
        return result
    if preflight and not preflight():
        result.status = "cancelled"
        return result
    result.actual = "text"
    if event:
        event("delivery_start", channel="text", fallback=result.fallback_reason)
    if picture_key:
        # A single sender action commits the caption and media to each channel together.
        caption = sanitize_outgoing("\n".join(bubbles))
        if not caption:
            return result
        with _reply_metadata(sender, reply, result.scene, reading_id=reading_id, result=result):
            complete = await _send_photo(sender, recipient, settings, picture_key, caption, reply_to, preflight)
        if not complete:
            if preflight and not preflight():
                result.status = "cancelled"
            elif getattr(sender, "delivery_status", "") in {"unknown", "cancelled"}:
                result.status = sender.delivery_status
            return result
        result.picture_key = picture_key
        result.delivered.append(caption)
    elif text_mode == "bubbles":
        options = {"typing": True, "reply_to": reply_to}
        if isinstance(sender, Sender):
            options.update(delivered=result.delivered, max_bubbles=max_bubbles, delay_mult=delay_mult, preflight=preflight)
        with _reply_metadata(sender, reply, result.scene, reading_id=reading_id, result=result):
            complete = await sender.send_bubbles(recipient, bubbles, **options)
    else:
        options = {"typing": True}
        if isinstance(sender, Sender):
            options.update(delivered=result.delivered, preflight=preflight)
        with _reply_metadata(sender, reply, result.scene, reading_id=reading_id, result=result):
            complete = await sender.send_text(recipient, "\n".join(bubbles), **options)
    if complete and not result.delivered:
        result.delivered.extend(bubbles)
    result.status = "confirmed" if complete else "partial" if result.delivered else getattr(sender, "delivery_status", "failed") or "failed"
    if pref and result.fallback_reason:
        pref.note(result.fallback_reason)
    return result
