"""Attach late artwork to an already delivered scene without replaying its speech."""

from __future__ import annotations

import asyncio
import json
import logging
import time

from clients.sync.pictures import picture_path

log = logging.getLogger(__name__)


class SceneImages:
    def __init__(self, ctx, visuals):
        self.ctx, self.visuals = ctx, visuals
        self.tasks = set()
        self.lock = asyncio.Lock()
        self.closing = False
        self.db = ctx.memory.db
        self.db.execute("""CREATE TABLE IF NOT EXISTS scene_images(
            event TEXT PRIMARY KEY, at INTEGER NOT NULL, state TEXT NOT NULL, snapshot TEXT NOT NULL,
            reason TEXT DEFAULT '', picture TEXT DEFAULT '', cost REAL DEFAULT 0, record_id INTEGER)""")

    @property
    def channels(self):
        return getattr(self.ctx.sender, "companion_channels", None)

    def recent(self):
        return [
            {**dict(row), "snapshot": json.loads(row["snapshot"])}
            for row in self.db.query("SELECT * FROM scene_images ORDER BY rowid DESC LIMIT 50")
        ]

    def update(self, event, state, reason=""):
        self.db.execute(
            "UPDATE scene_images SET state=?,reason=? WHERE event=? AND state NOT IN ('cancelled','done')",
            (state, reason, event),
        )

    def cancel(self, event):
        return (
            self.db.execute(
                "UPDATE scene_images SET state='cancelled',reason='已停止补图，已提交的请求可能计费' "
                "WHERE event=? AND state IN ('waiting','running','ready')",
                (event,),
            ).rowcount
            > 0
        )

    def capture(self, reply, stack, now):
        if (
            not self.channels
            or self.closing
            or not self.visuals.options["scene_enabled"]
            or not self.ctx.settings.image_gen_enabled
        ):
            return
        role = stack.role_snapshot(now)
        who = role.character
        snapshot = dict(
            scene="together",
            location=who.location or (getattr(role, "phase", None) or {}).get("location", ""),
            at=now.isoformat(),
            mood=who.mood_text(),
            activity=who.activity,
            action=reply.action,
            text=reply.outgoing()[:300],
            idea=reply.scene_image[:350],
            outfit=str(getattr(who, "outfit", "")),
            style=self.visuals.options["scene_style"],
        )
        return snapshot

    def submit(self, event, reply, stack, now, *, snapshot=None):
        snapshot = snapshot if snapshot is not None else self.capture(reply, stack, now)
        if not event or not snapshot or self.closing or not self.visuals.options["scene_enabled"]:
            return
        if not snapshot["location"]:
            self.db.execute(
                "INSERT OR IGNORE INTO scene_images(event,at,state,snapshot,reason) VALUES(?,?,'cancelled',?,?)",
                (event, int(time.time()), json.dumps(snapshot, ensure_ascii=False), "场景缺少可核对的地点"),
            )
            return
        if self.db.execute(
            "INSERT OR IGNORE INTO scene_images(event,at,state,snapshot) VALUES(?,?,'waiting',?)",
            (event, int(time.time()), json.dumps(snapshot, ensure_ascii=False)),
        ).rowcount:
            self.schedule(event)

    def schedule(self, event):
        if self.closing:
            return
        task = asyncio.create_task(self.run(event))
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    def recover(self):
        self.db.execute(
            "UPDATE scene_images SET state='unknown',reason='服务中断，结果待核对，不自动重试' WHERE state='running'"
        )
        for row in self.db.query("SELECT event FROM scene_images WHERE state IN ('waiting','ready')"):
            self.schedule(row["event"])

    async def shutdown(self):
        self.closing = True
        tasks = list(self.tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    def target(self, event, picture=""):
        with self.channels.link.control.transaction() as db:
            row = db.execute("SELECT body FROM events WHERE id=? AND state='done'", (event,)).fetchone()
            if not row:
                return False
            body = json.loads(row[0])
            if body.get("role") != "assistant" or body.get("scene") != "together" or body.get("revoked"):
                return False
            if body.get("picture"):
                return body["picture"] == picture
            if picture:
                body.update(picture=picture, visual_kind="scene", media_version=1)
                db.execute(
                    "UPDATE events SET body=? WHERE id=?",
                    (json.dumps(body, ensure_ascii=False, sort_keys=True), event),
                )
                db.execute("INSERT INTO event_changes(id) VALUES(?)", (event,))
            return True

    async def run(self, event):
        async with self.lock:
            await self._run(event)

    async def _run(self, event):
        channels = self.channels
        acquired = False
        try:
            while not self.closing:
                row = self.db.query_one("SELECT * FROM scene_images WHERE event=?", (event,))
                if not row or row["state"] not in ("waiting", "ready"):
                    return
                if not self.visuals.options["scene_enabled"] or not self.ctx.settings.image_gen_enabled:
                    self.update(event, "cancelled", "生图已关闭")
                    return
                if not channels:
                    if time.time() - row["at"] > 3600:
                        self.update(event, "failed", "伴侣服务未连接")
                        return
                    await asyncio.sleep(5)
                    channels = self.channels
                    continue
                if time.time() - row["at"] > 3600 and row["state"] == "waiting":
                    self.update(event, "cancelled", "等待超时，未请求生图")
                    return
                if channels.acquire():
                    acquired = True
                    break
                await asyncio.sleep(5)
            if not acquired:
                return
            if row["state"] == "waiting":
                if not self.target(event):
                    self.update(event, "cancelled", "原消息已不可用")
                    return
                if not self.db.execute(
                    "UPDATE scene_images SET state='running' WHERE event=? AND state='waiting'", (event,)
                ).rowcount:
                    return
                s = json.loads(row["snapshot"])
                context = f"{s['location']}（拍摄时间 {s['at']}） {s['outfit']}，动作：{s['action']}"
                idea = "若叶睦出镜，画面从同处的对方视角呈现。不要画手机界面、台词或对方的反应。" + s["idea"]

                def allowed():
                    return (
                        self.visuals.options["scene_enabled"]
                        and self.ctx.settings.image_gen_enabled
                        and self.db.scalar("SELECT state FROM scene_images WHERE event=?", (event,))
                        == "running"
                        and self.target(event)
                    )

                async with asyncio.timeout(240):
                    result = await self.ctx.image_gen.generate(
                        idea,
                        source="scene",
                        style_hint=s["style"],
                        mood=s["mood"],
                        activity=s["activity"],
                        scene_context=context,
                        preflight=allowed,
                    )
                picture = result.get("picture_key", "")
                if not result.get("ok") or not picture:
                    reason = str(result.get("error") or "未生成图片")[:160]
                    self.update(event, "unknown" if "超时" in reason else "failed", reason)
                    return
                self.db.execute(
                    "UPDATE scene_images SET picture=?,cost=?,record_id=?,"
                    "state=CASE WHEN state='running' THEN 'ready' ELSE state END WHERE event=?",
                    (picture, result.get("estimated_cost_cny", 0), result.get("id"), event),
                )
            else:
                picture = row["picture"]
            if self.db.scalar("SELECT state FROM scene_images WHERE event=?", (event,)) != "ready":
                return
            if not self.visuals.options["scene_enabled"] or not self.ctx.settings.image_gen_enabled:
                self.update(event, "cancelled", "生图已关闭，未挂图")
            elif not picture_path(self.ctx.settings.data_dir, picture).is_file() or not self.target(
                event, picture
            ):
                self.update(event, "failed", "原消息或图片已不可用")
            else:
                self.update(event, "done")
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.warning("现场画面未完成 %s", type(exc).__name__)
            self.update(event, "unknown", "请求中断或超时，未自动再次计费")
        finally:
            if acquired:
                channels.release()
