"""Use the existing bot as the sole PC execution engine for QQ and paired clients."""
import asyncio
import base64
import json
import re
import time
from contextvars import ContextVar
from itertools import groupby
from pathlib import Path, PureWindowsPath
from urllib.parse import urlsplit
from urllib.request import url2pathname
from uuid import NAMESPACE_URL, UUID, uuid5

from app.companion.state import contact_scene, message_scene, snapshot
from app.core.logging import get_logger
from app.desktop.reactions import mood_emotion
from app.llm.output import split_action_and_speech
from app.qq.client import OneBotError, OneBotNotConnected
from app.qq.models import ImageRef, IncomingMessage, Segment, image_segment, text_segment

log = get_logger("companion.channels")
MAX_QQ_MEDIA_BYTES = 30 * 1024 * 1024


def _local_media_path(spec: str) -> Path | None:
    if spec.lower().startswith("file:"):
        uri = urlsplit(spec)
        if uri.netloc.lower() not in {"", "localhost"}:
            return None
        spec = url2pathname(uri.path)
    path = Path(spec)
    return path if path.is_absolute() else None


def ensure_qq_outbox(db):
    db.execute(
        "CREATE TABLE IF NOT EXISTS qq_outbox("
        "seq INTEGER PRIMARY KEY, action TEXT NOT NULL UNIQUE, user_id INTEGER NOT NULL, payload TEXT NOT NULL)"
    )


def queue_qq(db, action, user, payload):
    db.execute("INSERT OR IGNORE INTO qq_outbox(action,user_id,payload) VALUES(?,?,?)",
               (action, user, json.dumps(payload, ensure_ascii=False)))
    db.execute("INSERT OR REPLACE INTO deliveries VALUES(?,'qq','queued')", (action,))


class HostedChannels:
    def __init__(self,ctx,link):
        self.ctx,self.link=ctx,link
        self.work_count=0
        self.scene=ContextVar("delivery_scene",default=None)
        self.reply_meta = ContextVar("reply_meta", default=None)
        self.delivery_target=ContextVar("delivery_target",default=None)
        self.wakeup_reply = ContextVar("wakeup_reply", default=False)
        self.dialog=asyncio.Lock()
        self.view={}
        self.worker=None
        self.closed=False
        self.link.busy=self.busy
        self.link.view=lambda: self.view
        self.link.open_chat=self.queue_open
        if moments := getattr(ctx, "moments", None):
            self.link.moments_service = moments
            self.link.moments_notice = moments.latest_notice
        from app.media_originals import MediaOriginals
        recordings=MediaOriginals(ctx.memory.db)
        self.link.voice_file=lambda key: recordings.get(key,kind="speech")
        if world := getattr(ctx.memory, "world_id", ""):
            self.link.runtime["world"] = world
        self.link.channel_enabled=lambda: self.ctx.settings.client_channel_enabled
        with link.control.transaction() as db:
            db.execute("CREATE TABLE IF NOT EXISTS deliveries(action TEXT,channel TEXT,status TEXT,PRIMARY KEY(action,channel))")
            ensure_qq_outbox(db)
            db.execute("CREATE TABLE IF NOT EXISTS chat_open(day TEXT PRIMARY KEY, scene TEXT NOT NULL)")
            self.pending_open = bool(db.execute("SELECT 1 FROM chat_open LIMIT 1").fetchone())
            db.execute("UPDATE events SET state='interrupted' WHERE state='running'")
        ctx.sender.companion_channels=self
        ctx.memory.scheduler.authority=self
    def busy(self):
        return bool(self.work_count or self.ctx.pipeline._after_tasks or
                    any(t and not t.done() for t in (self.ctx._weather_task,self.ctx._asr_task,self.ctx._tts_task,self.ctx._napcat_task)) or
                    any(m._consolidate_task and not m._consolidate_task.done() for m in
                        (self.ctx.memory,*self.ctx.memory._worlds.values())))
    def acquire(self):
        with self.link.lock:
            if self.closed:
                return False
            s=self.link.control.status()
            if s["owner"] != "pc" or (s["phase"] != "ready" and not self.link.recover_disconnected_follower()):
                return False
            self.work_count+=1
            return True
    def release(self):
        with self.link.lock:
            self.work_count-=1
    def coordination_state(self, db=None):
        # During final append use the very same transaction, including after media IO.
        if db is None:
            with self.link.control.transaction() as connection:
                return self.coordination_state(connection)
        row = db.execute(
            "SELECT owner,phase,epoch,EXISTS(SELECT 1 FROM events WHERE state IN ('queued','running') "
            "AND json_extract(body,'$.role')='user') AS pending FROM control WHERE slot=1"
        ).fetchone()
        return (not self.closed and row["owner"] == "pc" and row["phase"] == "ready",
                row["epoch"], bool(row["pending"]))

    def has_queued_chat(self, since, now):
        with self.link.control.transaction() as db:
            return db.execute(
                "SELECT 1 FROM events WHERE state IN ('queued','running') AND json_extract(body,'$.role')='user' "
                "AND json_extract(body,'$.at') BETWEEN ? AND ? LIMIT 1", (since, now),
            ).fetchone() is not None
    def mark(self,action,channel,status):
        with self.link.control.transaction() as db:
            db.execute("INSERT OR REPLACE INTO deliveries VALUES(?,?,?)",(action,channel,status))

    def receipt(self, action):
        with self.link.control.transaction() as db:
            return dict(db.execute("SELECT channel,status FROM deliveries WHERE action=?", (action,)))

    async def flush_qq_outbox(self):
        if not self.ctx.settings.qq_channel_enabled or not self.ctx.client.connected:
            return
        owner = self.ctx.access.owner()
        if owner is None:
            return
        with self.link.control.transaction() as db:
            row = db.execute("SELECT * FROM qq_outbox WHERE user_id=? ORDER BY seq LIMIT 1",
                             (owner.peer_id,)).fetchone()
            if not row:
                return
            # Claim before network I/O. After a crash, unknown receipts need reconciliation.
            db.execute("DELETE FROM qq_outbox WHERE action=?", (row["action"],))
            db.execute("UPDATE deliveries SET status='unknown' WHERE action=? AND channel='qq'", (row["action"],))
        payload = json.loads(row["payload"])
        try:
            message_id = await self.ctx.client.send_private_msg(owner.peer_id, payload)
        except OneBotNotConnected:
            with self.link.control.transaction() as db:
                db.execute("INSERT INTO qq_outbox(seq,action,user_id,payload) VALUES(?,?,?,?)", tuple(row))
                db.execute("UPDATE deliveries SET status='queued' WHERE action=? AND channel='qq'", (row["action"],))
        except Exception as exc:
            status = "failed" if isinstance(exc, OneBotError) else "unknown"
            self.mark(row["action"], "qq", status)
            log.warning("QQ 补发%s · action=%s · %s", status, row["action"], exc)
        else:
            self.mark(row["action"], "qq", "confirmed")
            self.ctx.memory.db.execute("UPDATE delivery_actions SET message_id=? WHERE id=?",
                                       (message_id, row["action"]))
            log.info("QQ 补发已确认 · action=%s · message_id=%s", row["action"], message_id)
    async def deliver(self,action,user,payload):
        meta = self.reply_meta.get() or {}
        scene = meta.get("scene") or self.scene.get()
        if scene is None and hasattr(self.ctx.memory, "role_snapshot"):
            scene = contact_scene(self.ctx.memory.role_snapshot(), f"private:{user}")
        elif scene is None:
            current = snapshot(self.ctx.memory)
            scene = message_scene(current.get("scene"), current.get("presence"))
        else:
            scene = message_scene(scene)
        target=self.delivery_target.get()
        raw_text = "".join(str(item["data"].get("text", "")) for item in payload if item["type"] == "text")
        explicit_action = "" if meta.get("_action_sent") else str(meta.get("action") or "")
        cue_action, clean_speech = split_action_and_speech(raw_text, explicit_action)
        first=None
        if target in (None, "app") and self.ctx.settings.client_channel_enabled:
            media={}
            if any(item["type"] in ("image","record") for item in payload):
                try:
                    media=await asyncio.to_thread(self.app_media,payload)
                except (ValueError,OSError):
                    from app.core.logging import get_logger
                    get_logger("companion.channels").warning("伴侣附件暂时无法保存")
            if meta.get("expected_photo") and meta["expected_photo"] != media.get("picture"):
                raise OneBotError("send_private_msg", -1, "伴侣未能保存照片")
            if meta.get("visual") and not media.get("picture"):
                raise OneBotError("send_private_msg", -1, "伴侣未能保存表情包")
            if clean_speech or cue_action or media:
                body = {"scene": scene, "text": clean_speech, "at": int(time.time()), "role": "assistant", **media}
                if cue_action and not clean_speech and not media and scene == "together":
                    body["quiet_action"] = True
                first_turn_bubble = not meta.get("_cue_sent")
                if media.get("voice") and (voice_text := str(meta.get("voice_text") or "").strip()):
                    body["voice_text"] = voice_text
                if first_turn_bubble and (reading_id := meta.get("reading_id")):
                    body["reading_id"] = int(reading_id)
                cue = {key: value for key, value in (
                    ("action", cue_action),
                    ("emotion", meta.get("emotion") if (first_turn_bubble or cue_action) else None),
                    ("mood", meta.get("mood") if (first_turn_bubble or cue_action) else None),
                ) if value}
                if cue:
                    body["cue"] = cue
                if first_turn_bubble and (meta.get("emotion") or meta.get("gesture")):
                    body["reaction"] = {"emotion": str(meta.get("emotion") or "calm"),
                                        "gesture": str(meta.get("gesture") or "")}
                if isinstance(meta, dict):
                    if cue_action:
                        meta["_action_sent"] = True
                    meta["_cue_sent"] = True
                from app.companion.coordination import outgoing
                ticket = outgoing.get()
                with self.link.control.transaction() as db:
                    if ticket and not ticket.valid(control_db=db):
                        raise OneBotNotConnected("后台草稿已撤回，未写入伴侣")
                    ident="delivery-"+action
                    if media.get("picture") and meta.get("visual"):
                        body["visual"] = meta["visual"]
                    self.link.control.append_in(db, ident, body, "done")
                    meta.setdefault("_first_id", ident)
                    if "picture" in media:
                        meta["_picture"] = media["picture"]
                    first=db.execute("SELECT seq FROM events WHERE id=?",(ident,)).fetchone()[0]
                    db.execute("INSERT OR REPLACE INTO deliveries VALUES(?,'app','stored')",(action,))
            else:
                self.mark(action,"app","unsupported")
        if target in (None, "qq") and self.ctx.settings.qq_channel_enabled:
            qq_payload = payload
            if scene == "remote" and clean_speech and cue_action:
                qq_payload = []
                for is_text, group in groupby(payload, key=lambda item: item["type"] == "text"):
                    segments = list(group)
                    if not is_text:
                        qq_payload.extend(segments)
                        continue
                    segment_text = "".join(str(item["data"].get("text", "")) for item in segments)
                    _, speech = split_action_and_speech(segment_text, cue_action)
                    if speech == segment_text.strip():
                        qq_payload.extend(segments)
                    elif speech:
                        item = segments[0]
                        qq_payload.append({**item, "data": {**item["data"], "text": speech}})
            self.mark(action,"qq","unknown")
            try:
                if getattr(self.ctx.settings, "cloud_brain_mode", False):
                    qq_payload = await asyncio.to_thread(self.qq_media_payload, qq_payload)
                mid=await self.ctx.client.send_private_msg(user,qq_payload)
            except Exception as exc:
                status = "failed" if isinstance(exc, OneBotError | OneBotNotConnected) else "unknown"
                if (first is not None and self.ctx.settings.qq_channel_enabled and isinstance(exc, OneBotNotConnected)
                        and all(part["type"] in {"text", "reply"} for part in qq_payload)):
                    with self.link.control.transaction() as db:
                        queue_qq(db, action, user, qq_payload)
                    status = "queued"
                else:
                    self.mark(action, "qq", status)
                log.warning("QQ 投递%s · action=%s · %s", status, action, exc)
                if first is None:
                    raise
            else:
                self.mark(action,"qq","confirmed")
                return mid
        if first is None:
            raise OneBotNotConnected("没有可以投递当前内容的渠道")
        # App journal IDs are distinct from positive OneBot message numbers.
        return -first

    def qq_media_payload(self, segments):
        settings = self.ctx.settings
        roots = (settings.stickers_dir.resolve(), (settings.data_dir / "tts").resolve())
        result = []
        for segment in segments:
            if segment["type"] in {"image", "record"}:
                spec = str(segment["data"].get("file", ""))
                path = _local_media_path(spec)
                if path is not None or spec.lower().startswith("file:") or PureWindowsPath(spec).anchor:
                    try:
                        if path is None:
                            raise ValueError
                        path = path.resolve()
                        if (not any(path.is_relative_to(root) for root in roots) or not path.is_file()
                                or path.stat().st_size > MAX_QQ_MEDIA_BYTES):
                            raise ValueError
                        with path.open("rb") as file:
                            raw = file.read(MAX_QQ_MEDIA_BYTES + 1)
                        if len(raw) > MAX_QQ_MEDIA_BYTES:
                            raise ValueError
                    except (OSError, ValueError, RuntimeError) as exc:
                        raise OneBotError("send_private_msg", -1, "本地附件不可用或超过 30 MiB") from exc
                    media = "base64://" + base64.b64encode(raw).decode("ascii")
                    segment = {**segment, "data": {**segment["data"], "file": media}}
            result.append(segment)
        return result

    def app_media(self,segments):
        from app.media_originals import MediaOriginals
        from clients.sync.pictures import store_picture
        settings=self.ctx.settings
        result={}
        for seg in segments:
            kind=seg["type"]
            if kind not in ("image","record"):
                continue
            path = _local_media_path(str(seg["data"].get("file", "")))
            root=settings.stickers_dir if kind=="image" else settings.data_dir/"tts"
            if path is None or not path.resolve().is_relative_to(root.resolve()) or not path.is_file():
                continue
            if kind=="image" and path.stat().st_size<=8*1024**2:
                result["picture"]=store_picture(settings.data_dir,base64.b64encode(path.read_bytes()).decode("ascii"))
            elif kind=="record" and re.fullmatch(r"voice-[a-fA-F0-9]{32}\.wav",path.name) and path.stat().st_size<=MAX_QQ_MEDIA_BYTES:
                originals=MediaOriginals(self.ctx.memory.db)
                result["voice"]=originals.store(path,"speech")
                result["expires"]=originals.db.scalar("SELECT expires FROM media_originals WHERE digest=?",(result["voice"],))
        return result
    async def qq_message(self,message):
        # Gateway has already preserved and debounced this input. Stop before the first model call.
        async with self.dialog:
            while not self.acquire():
                if self.closed or self.ctx._stopping:
                    return
                await asyncio.sleep(.15)
            try:
                if self.ctx.settings.client_channel_enabled:
                    ident="qq-"+(message.receipt_ids[-1] if message.receipt_ids else
                                str(uuid5(NAMESPACE_URL,f"{message.conversation_id}:{message.message_id}")))
                    with self.link.control.transaction() as db:
                        self.link.control.append_in(db,ident,{"role":"user","text":message.display_text() if not message.text else message.text,
                            "scene":"remote","at":message.timestamp},"done")
                await self.handle(message,"remote")
            finally:
                self.release()
    async def handle(self,msg,scene):
        # Only the shared evidence resolver may change the scene.
        marker=self.scene.set(scene)
        try:
            await self.ctx.on_message(msg)
        finally:
            self.scene.reset(marker)
    def start(self):
        from app.companion.media_input import uploads
        uploads(self.link)
        self.refresh_profile()
        self.ctx.gateway.bind(self.qq_message)
        self.worker=asyncio.create_task(self.run())
    def queue_open(self, scene):
        from app.proactive.routines import GREET, enabled

        if scene not in ("remote", "together"):
            raise ValueError("聊天场景无效")
        if not self.ctx.settings.client_channel_enabled or not enabled(self.ctx.settings, GREET):
            return {"ok": True}
        day = self.ctx.clock.now().date().isoformat()
        with self.link.control.transaction() as db:
            owner = db.execute("SELECT owner FROM control").fetchone()[0]
            if owner != "pc":
                return {"ok": True}
            db.execute("INSERT OR IGNORE INTO chat_open VALUES(?,?)", (day, scene))
            self.pending_open = True
        return {"ok": True}
    async def greet_open_chat(self):
        from app.proactive.routines import GREET, fulfill

        if not self.pending_open:
            return
        day = self.ctx.clock.now().date().isoformat()
        with self.link.control.transaction() as db:
            db.execute("DELETE FROM chat_open WHERE day<?", (day,))
            row = db.execute("SELECT scene FROM chat_open WHERE day=?", (day,)).fetchone()
            self.pending_open = False
        if row is None:
            return
        marker = self.scene.set(row["scene"])
        try:
            await fulfill(self.ctx, GREET, channel="app")
        finally:
            self.scene.reset(marker)
            with self.link.control.transaction() as db:
                db.execute("DELETE FROM chat_open WHERE day=?", (day,))
    def refresh_profile(self):
        from app.memory.adaptation import AdaptationStore
        from app.onboarding import background
        s=self.ctx.settings
        stack=self.ctx.memory
        habits=AdaptationStore(stack.db,stack.world_id).listing(s.data_dir)
        core = self.ctx.persona.load().text
        from app.companion.autonomy import ASSOCIATION_POLICY, GUIDANCE
        from app.companion.recollection import MOBILE_POLICY
        self.link.runtime={"autonomy_guidance":GUIDANCE,
            "visuals":self.ctx.visuals.mobile() if hasattr(self.ctx, "visuals") else {},"association_policy":ASSOCIATION_POLICY,
            "recollection_policy":MOBILE_POLICY,
            "world":stack.world_id,"core":core,"opening":background(stack.db,stack.world_id),
            "habits":[{k:item[k] for k in ("trigger","behavior")} for item in habits["items"] if item["effective"]],
            "params":{k:s.current_value(k) for k in ("timezone","sleep_start","sleep_end","sleep_reply_enabled","sleep_reply_text","llm_chat_model","llm_chat_temperature",
                "companion_memory_mode","llm_chat_max_tokens","llm_embedding_model","llm_vision_model","history_turns","recall_budget_tokens",
                "contact_near","contact_remote","contact_life_enabled","contact_gesture_enabled","contact_wish_enabled",
                "proactive_enabled","proactive_daily_max","proactive_cooldown_min","proactive_greet_daily","proactive_bedtime_daily")}}
        owner = self.ctx.access.owner()
        if owner:
            self.link.runtime["params"]["proactive_daily_max"] = self.ctx.access.proactive_quota(owner)
            self.link.runtime["params"]["proactive_enabled"] = bool(s.proactive_enabled and any(
                t.key == owner.key for t in self.ctx.access.proactive_targets()))
    async def run(self):
        from app.life.dashboard import director_view

        refresh = profile_refresh = 0
        while not self.closed:
            await asyncio.sleep(.25)
            if self.ctx._stopping:
                return
            try:
                self.link.recover_disconnected_follower()
            except Exception:
                log.exception("伴侣交接检查失败，稍后重试")
            if time.monotonic() >= refresh and self.acquire():
                try:
                    try:
                        view = self.ctx.memory.role_snapshot(self.ctx.clock.now())
                        self.view = {
                            "current": {**view.public(), "mood_emotion": mood_emotion(getattr(view, "character", None))},
                            "phases": (view.plan or {}).get("phases", []),
                            **director_view(self.ctx.memory, view, weather=self.ctx.weather, moments=self.ctx.moments),
                        }
                    except Exception:
                        log.exception("伴侣日程刷新失败，保留上次快照")
                    if time.monotonic() >= profile_refresh:
                        profile_refresh = time.monotonic() + 60
                        try:
                            self.refresh_profile()
                            await asyncio.to_thread(self.link.prune_expired_chunks)
                        except Exception:
                            log.exception("伴侣离线档案维护失败，稍后重试")
                finally:
                    self.release()
                refresh = time.monotonic() + 15
            async with self.dialog:
                if not self.acquire():
                    continue
                try:
                    try:
                        await self.flush_qq_outbox()
                        if self.pending_open and not self.ctx._dialog_lock.locked():
                            async with self.ctx._dialog_lock:
                                await self.greet_open_chat()
                    except Exception:
                        log.exception("伴侣补发或问候任务失败")
                    if not self.ctx.settings.client_channel_enabled or not self.ctx.models.is_available("chat"):
                        continue
                    from app.companion.modes import activity
                    settings = self.ctx.settings
                    items = self.link.control.claim_batch(
                        max(0.0, float(settings.debounce_seconds)),
                        instant_ptt=activity(settings) == "video" and settings.companion_watch_instant_ptt,
                    )
                    if items:
                        try:
                            await self.process_batch(items)
                        except Exception:
                            log.exception("伴侣输入需要核对")
                finally:
                    self.release()
    async def process(self, ident, body):
        await self.process_batch([(ident, body)])

    async def process_batch(self, items: list[tuple[str, dict]]) -> None:
        if not items:
            return
        state = "interrupted"
        ids = [ident for ident, _ in items]
        try:
            owner = self.ctx.access.owner()
            if not owner:
                return
            scene = items[0][1].get("scene", "remote")
            meta = {"scene_mode": items[0][1].get("scene_mode"), "client_id": ids[-1], "batch_ids": ids, "scene": scene, "source": "companion"}
            if items[0][1].get("source") == "companion_ptt":
                meta["source"] = "companion_ptt"
            if kind := items[0][1].get("interaction"):
                from app.companion.encounter import receive
                from app.life.timeline import settle

                body = items[0][1]
                try:
                    async with self.ctx._dialog_lock:
                        stack = self.ctx.memory.for_world(owner.world_id)
                        settle(stack, self.ctx.clock.now())
                        if abs(self.ctx.clock.now().timestamp() - body["at"]) > 180:
                            note = "现场操作已过期，没有改变此刻的状态。"
                        else:
                            result = await receive(self.ctx, stack, owner.key, kind, body["text"], ids[0])
                            note = result.note
                            view = stack.role_snapshot()
                            self.view = {**self.view, "current": {**view.public(), "mood_emotion": mood_emotion(view.character)}}
                except Exception:
                    log.exception("现场操作未完成")
                    note = "现场状态暂时无法确认，动作没有转为对白。"
                if note:
                    with self.link.control.transaction() as db:
                        self.link.control.append_in(db, "reply-" + ids[0], {
                            "role": "assistant", "source": "scene_result", "scene": "together",
                            "text": note, "at": int(time.time())}, "done")
                    state = "done"
                    return
                projected = ("（" + result.seen + "）" if result.seen else "") + result.speech
                items = [(ids[0], {**body, "text": projected})]
                meta.update(face_action=True, spoken=result.speech)
            texts, segments, images = [], [], []
            for ident, body in items:
                mid = UUID(ident).int % (2**61) + 2**61
                info = body.get("media_info")
                text = body["text"].strip()
                if body.get("media") and isinstance(info, dict) and info.get("id") == ident:
                    name = info.get("name")
                    focus = info.get("focus")
                    if isinstance(name, str) and isinstance(focus, str):
                        text = focus.strip()
                        meta["media"] = body["media"]
                        segments.append(Segment("file", {"name": name, "companion_media": body["media"],
                                                          "media_kind": body.get("media_kind")}, mid))
                if text:
                    texts.append(text)
                    segment = text_segment(text)
                    segment.source_message_id = mid
                    segments.append(segment)
                if key := body.get("document"):
                    name = body.get("document_name", "")
                    meta.update(document=key, document_name=name)
                    segments.append(Segment("file", {"name": name, "companion_document": key}, mid))
                if isinstance(body.get("quote"), dict):
                    meta["quote"] = body["quote"]
                for index, field in enumerate(("picture", "original")):
                    if key := body.get(field):
                        meta[field] = key
                        images.append(ImageRef(file=key, source_message_id=mid, item=index, companion_picture=key))
                        segment = image_segment(key)
                        segment.source_message_id = mid
                        segments.append(segment)
            msg = IncomingMessage(mid, owner.peer_id, 0, "private", "\n".join(texts), segments, images,
                                  "", items[-1][1]["at"], companion_meta=meta)
            await self.handle(msg, scene)
            state = "done"
        finally:
            with self.link.control.transaction() as db:
                db.executemany("UPDATE events SET state=? WHERE id=? AND state='running'",
                               [(state, ident) for ident in ids])
    async def stop(self):
        self.closed=True
        with self.link.lock:
            self.link.moments_service = None
            self.link.moments_notice = lambda: None
        if self.worker:
            await self.worker
