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
from uuid import uuid4

from app.companion.state import contact_scene, message_scene
from app.companion.modes import autoplay, game_budget, video_voice
from app.desktop.reactions import LABELS, reply_signal
from app.llm.finalize import voice_script
from app.llm.output import normalize_reply
from app.llm.protocol import RECORDING_ACTION, voice_action
from app.qq.models import Segment, image_segment, text_segment
from app.qq.sender import Sender, sanitize_outgoing
from app.tts import TTSService, has_spoken_content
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
    first_voice_ms: int | None = None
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
                    reading_id: int | None = None, result=None, visual=None):
    channels = getattr(sender, "companion_channels", None)
    reply_meta = getattr(channels, "reply_meta", None)
    if reply_meta is None:
        yield {}
        return

    signal = reply_signal(reply, reply.outgoing())
    metadata = {"scene": scene, "action": reply.action, "emotion": signal["emotion"], "gesture": signal["gesture"],
                "mood": LABELS.get(signal["emotion"], "平静")}
    if reading_id is not None:
        metadata["reading_id"] = reading_id
    if visual:
        metadata["visual"] = visual
    token = reply_meta.set(metadata)
    try:
        yield metadata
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
               progress: Delivery | None = None, watch_input=None, allow_split=True, ticket=None, proactive: bool = False, picture_key: str = "") -> Delivery:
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
    from app.core.time_awareness import guard

    normalize_reply(reply)
    guard(reply, now, settings, user_text=user_text)
    result = progress if progress is not None else Delivery(reply.delivery_channel)
    result.scene = message_scene(recorded)
    object_role = None
    if reply.action and not prepare_only and getattr(settings, "life_objects_enabled", False) and hasattr(stack, "role_snapshot"):
        from app.life import belongings
        object_role = stack.role_snapshot(now)
        reply.action = belongings.guard(stack, object_role, reply.action, now, recipient.conversation_id)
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
                        prepare_only=prepare_only, picture_key=picture_key, watch_input=watch_input, allow_split=allow_split, event=event, delay_mult=delay_mult, reading_id=reading_id, ticket=ticket, exits=exits)
    except asyncio.CancelledError:
        if result.delivered:
            result.status = "partial"
        raise
    if object_role and result.action and result.status == "confirmed":
        from app.life import belongings
        try:
            current = stack.role_snapshot(stack.clock.now())
            if belongings.scene(current) == belongings.scene(object_role):
                source = "reply:" + str(result.event_id or message_id or uuid4().hex)
                belongings.after_reply(stack, current, result.action, current.now, source)
        except Exception:
            logging.getLogger(__name__).exception("未记录物品变化，保留已送达的回复")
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


def _watch_parts(script: str) -> tuple[str, ...]:
    """Only cut a checked reply once, at an unambiguous complete sentence."""
    if len(script) < 20 or re.search(
        r'[0-9“”「」『』《》"【】]|https?://|但是|可是|并非|不是|其实不|除非|如果|改成|提醒|已经为你',
        script,
    ):
        return (script,)
    for end in re.finditer(r"[。！？!?]+", script):
        cut = end.end()
        if 6 <= cut <= 70 and len(script) - cut >= 8:
            left, right = script[:cut], script[cut:]
            if has_spoken_content(left) and has_spoken_content(right):
                return left, right
    return (script,)


async def _send(*, result: Delivery, sender: Any, recipient: Any, reply: Any, stack: Any, settings: Any,
               now: Any, tts: Any = None, user_text: str = "", message_id: Any = "",
               reply_to: Any = None, preflight: Any = None, text_mode: str = "text",
               max_bubbles: int = 4, delay_mult: float = 1.0, prepare_only: bool = False,
               event: Any = None, reading_id: int | None = None, ticket=None, exits=None, watch_input=None, allow_split=True, picture_key: str = "") -> Delivery:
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
    # A watch session changes delivery, never the persisted conversation preference.
    watching = video_voice(settings) and (not pref or pref.state()["mode"] != "text_only")
    generation = getattr(tts, "watch_generation", None)

    def watch_current():
        return video_voice(settings) and getattr(tts, "watch_generation", None) == generation

    requested = watching or intended or habit or bool(pref and pref.active_request(now))
    allowed = watching or reply.delivery_channel != "text" or bool(pref and pref.active_request(now))
    result.requested = "voice" if requested and allowed else reply.delivery_channel
    result.selection_reason = ("user_request" if pref and pref.active_request(now) else
                               "role_choice" if intended else "habit" if habit else "ordinary_preference")
    if watching:
        result.selection_reason = "watch_video"
    chosen = watching or (allowed and bool(pref and pref.choose(reply, settings, now, habit_request=intended or habit)))
    if (reply.action and not reply.spoken_bubbles()) or game_budget(settings) or picture_key or (result.choice and result.choice.item) or denies_voice(reply):
        chosen = False
    if preflight and not preflight():
        result.status = "cancelled"
        return result
    audio = b""
    script = ""
    parts = ()
    watch_key = ""
    began = time.perf_counter()

    async def synthesize(part, index):
        if event:
            event("tts_start", reason=result.selection_reason)
        started = time.perf_counter()
        try:
            opts = {"watch_key": watch_key, "continuation": bool(index)} if watch_key else {}
            if isinstance(tts, TTSService) and not requested and not getattr(settings, "tts_random_cold_start", False):
                opts["warm_only"] = True
            speech = await tts.synthesize(part, emotion=reply.emotion, **opts)
            if event:
                event("tts_result", ok=bool(speech.ok and speech.audio))
            if speech.ok and speech.audio:
                return speech
            result.fallback_reason = ("cold_text" if getattr(speech, "error", "") == "cold_text"
                                      else "synthesis_failed")
        except Exception:
            result.fallback_reason = "synthesis_error"
        finally:
            result.tts_ms += round((time.perf_counter() - started) * 1000)

    if chosen:
        try:
            script = voice_script(reply, full=True)
            if tts is None or not tts.enabled:
                result.fallback_reason = "voice_unavailable"
            elif watching and re.search(r"https?://|www[.]", script, re.I):
                result.fallback_reason = "link_in_dialogue"
            elif not script or len(script) > 180:
                result.fallback_reason = "no_speech_or_too_long"
            else:
                parts = (script,)
                if watching and not prepare_only:
                    if isinstance(tts, TTSService):
                        watch_key = watch_input or uuid4().hex
                    if (allow_split and max_bubbles > 1 and not reading_id and not reply.material_ids
                            and getattr(settings, "companion_watch_split_voice", True)):
                        parts = _watch_parts(script)
                synthesis = await synthesize(parts[0], 0)
                audio = synthesis.audio if synthesis else b""
        except Exception:
            result.fallback_reason = "synthesis_error"
    elif requested:
        result.fallback_reason = "photo_caption" if picture_key else "text_preference_or_cooldown"
    if watching and not watch_current():
        result.status = "cancelled"
        return result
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
    if watching and not watch_current():
        result.status = "cancelled"
        return result
    if audio and not game_budget(settings):
        def valid():
            return (not watching or watch_current()) and not game_budget(settings) and (not preflight or preflight())

        options = {"preflight": valid} if isinstance(sender, Sender) else {}
        with _reply_metadata(sender, reply, result.scene, reading_id=reading_id, result=result) as meta:
            for index, part in enumerate(parts):
                if index:
                    result.status = "partial"
                    if not valid():
                        return result
                    synthesis = await synthesize(part, index)
                if not valid():
                    result.status = "partial" if result.delivered else "cancelled"
                    return result
                if synthesis:
                    if event:
                        event("delivery_start", channel="voice")
                    meta["voice_text"] = part
                    sent = await sender.send_voice(recipient, synthesis.audio, reply_to=None if index else reply_to, **options)
                    if sent:
                        result.actual, result.status = "voice", "confirmed"
                        result.delivered.append(part)
                        if not index:
                            result.first_voice_ms = round((time.perf_counter() - began) * 1000)
                            if pref and (not watching or pref.active_request(now)):
                                pref.delivered(now)
                        if watching and watch_current() and autoplay(settings) and isinstance(tts, TTSService):
                            try:
                                tts.confirm_watch(synthesis)
                            except Exception:
                                logging.getLogger(__name__).warning("语音已送达，自动播放未启动", exc_info=True)
                        continue
                    status = getattr(sender, "delivery_status", "")
                    if status in {"unknown", "cancelled"}:
                        result.status = "partial" if index and status == "cancelled" else status
                        if status == "unknown":
                            result.actual = "voice"
                        return result
                    result.fallback_reason = "voice_send_failed"
                if not index:
                    break
                # Never replay the confirmed prefix, even when the next synthesis fails.
                meta.pop("voice_text", None)
                reply.memory_note = ""
                if valid() and await sender.send_text(recipient, part, typing=False, **options):
                    result.delivered.append(part)
                    result.actual, result.status = "mixed", "confirmed"
                elif getattr(sender, "delivery_status", "") == "unknown":
                    result.status = "unknown"
                return result
            else:
                return result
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
        with _reply_metadata(sender, reply, result.scene, reading_id=reading_id, result=result) as meta:
            meta["expected_photo"] = picture_key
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
