"""Read-only projections of existing photos and memories. Annotations never copy media."""
from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta

from app.companion import desk

KEY = re.compile("[0-9a-f]{64}")
PRIVATE = (
    "相册里只给已留存的文字线索，不代表此刻看过原图。没有合适的就略过。"
    "album_keep 可私下收藏一张近期共同照片，album_recall 可独自翻看一段旧事；"
    "只填 album_id 和一句 reflection（感受，不补画面或事实）。两个动作均不发消息。"
)
DIRECTION = PRIVATE + (
    "若想聊起旧事可按原有联系条件选 contact_brief 或 contact_full，填相应 album_id，"
    "用共同经历作为话题，不能引用私下感受或催对方回应。"
)


async def private_picture(ctx, role, source, topic, framing, ticket):
    """Use only the chosen occurrence and the shared image budget. No public post."""
    service = getattr(ctx, "image_gen", None)
    if not service or not ctx.settings.autonomy_album_enabled or not service.usage_today()["canAutoGenerate"]:
        return ""
    framing = framing if isinstance(framing, str) else ""
    kinds = {"closeup": "眼前物件的近景，", "wide": "保留环境与留白的广角构图，",
             "reflection": "利用原场景已有的反光取景，", "portrait": "若叶睦出镜，固定机位自然抓拍，"}
    result = await service.generate(
        kinds.get(framing, "") + topic, source="private_album", mood=role.character.mood_text(),
        scene_context=f"{source['location']}（发生时间 {source['at']}）", activity=source["note"],
        preflight=lambda: ctx.settings.autonomy_album_enabled and not ctx._stopping
        and not ctx.gateway.busy and (not ticket or ticket.valid()))
    return result.get("picture_key", "") if result.get("ok") else ""


def _key(stack):
    return f"album-notes:{stack.world_id}"


def annotations(stack):
    return json.loads(stack.db.get_meta(_key(stack)) or "{}")


def _save(stack, notes):
    stack.db.set_meta(_key(stack), json.dumps(notes, ensure_ascii=False, separators=(",", ":")))


def _photos(stack, start, end, tz, conversation=None, limit=None, ids=None):
    # Canonical messages only. A composite has an original but only the final photo is displayed.
    sql = """SELECT id,epoch,role,substr(content,1,260) AS caption,
        json_extract(meta_json,'$.picture') AS picture,
        json_extract(meta_json,'$.original') AS original FROM messages
        WHERE world_id=? AND epoch>=? AND epoch<? AND role IN ('user','assistant')
        AND instr(meta_json, '"picture"')>0 AND json_valid(meta_json) AND json_type(meta_json,'$.picture')='text'
        AND json_extract(meta_json,'$.visual') IS NULL
        AND coalesce(json_extract(meta_json,'$.delivery_status'),'') NOT IN ('failed','pending')"""
    params = [stack.world_id, start, end]
    if conversation:
        sql += " AND conversation_id=?"
        params.append(conversation)
    if ids is not None:
        if not ids:
            return
        sql += " AND id IN (" + ",".join("?" for _ in ids) + ")"
        params.extend(ids)
    sql += " ORDER BY epoch DESC,id DESC"
    if limit:
        sql += " LIMIT ?"
        params.append(limit)
    for r in stack.db.query(sql, params):
        if not KEY.fullmatch(r["picture"]):
            continue
        joint = bool(r["original"]) and r["role"] == "user"
        yield dict(id=f'm{r["id"]}', at=datetime.fromtimestamp(r["epoch"], tz).isoformat(), kind="合照" if joint else "你分享" if r["role"] == "user" else "睦分享",
                   text=r["caption"], picture=r["picture"], joint=joint)


def _exists(db, name):
    return db.scalar("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,))


def calendar(stack, now, month=""):
    first = date.fromisoformat((month or now.strftime("%Y-%m")) + "-01")
    if first.year < 1900 or first.year > 9998:
        raise ValueError("日期超出可用范围")
    start = datetime.combine(first, datetime.min.time(), tzinfo=now.tzinfo)
    end = (start + timedelta(days=32)).replace(day=1)
    lo, hi = start.date().isoformat(), end.date().isoformat()
    db, world = stack.db, stack.world_id
    notes = annotations(stack)
    items = []

    def put(row):
        if not lo <= row["at"][:10] < hi:
            return
        mark = notes.get(row["id"], {})
        row.update(favorite=mark.get("favorite", row.get("joint", False)), group=mark.get("group", ""),
                   kept=mark.get("kept", False), thought=mark.get("thought", ""), hidden=mark.get("hidden", False),
                   revision=mark.get("revision", 0))
        items.append(row)

    for row in _photos(stack, start.timestamp(), end.timestamp(), now.tzinfo):
        put(row)
    for p in desk.photos(stack):
        put(dict(id=f'p{p["id"]}', at=p["at"], kind="私人留影", text=p["idea"], picture=p["picture"]))
    if _exists(db, "moments_posts"):
        for r in db.query("""SELECT id,author,text,images_json,mood,created_at FROM moments_posts
                WHERE world_id=? AND deleted=0 AND created_at>=? AND created_at<?""",
                (world, start.timestamp(), end.timestamp())):
            pics = json.loads(r["images_json"]) or [""]
            for i, pic in enumerate(pics):
                put(dict(id=f'd{r["id"]}-{i}', at=datetime.fromtimestamp(r["created_at"], now.tzinfo).isoformat(),
                         kind="动态", text=r["text"][:400], mood=r["mood"],
                         picture=pic if isinstance(pic, str) and KEY.fullmatch(pic) else ""))
    for r in db.query("""SELECT id,day,title,summary,thoughts,emotion,location,time_of_day FROM episodes
            WHERE world_id=? AND day>=? AND day<? AND archived=0""", (world, lo, hi)):
        put(dict(id=f'e{r["id"]}', at=r["day"], kind="记忆", title=r["title"], text=r["summary"][:500],
                 mood=r["emotion"], place=r["location"], feeling=r["thoughts"][:300], period=r["time_of_day"]))
    for r in db.query("""SELECT id,at,kind,note FROM life_events WHERE at>=? AND at<?
            AND kind IN ('practice_finished','personal_moment','reading_found','personal_goal')
            AND json_valid(details_json) AND json_extract(details_json,'$.world_id')=?""", (lo, hi, world)):
        label = {"practice_finished": "实践", "reading_found": "阅读", "personal_moment": "生活", "personal_goal": "兴趣"}
        put(dict(id=f'l{r["id"]}', at=r["at"], kind=label[r["kind"]], text=r["note"][:300]))
    if _exists(db, "shared_media_notes"):
        for r in db.query("""SELECT rowid,content FROM shared_media_notes WHERE world=? AND json_valid(content)
                AND json_extract(content,'$.observed_at')>=? AND json_extract(content,'$.observed_at')<?""",
                (world, start.timestamp(), end.timestamp())):
            note = json.loads(r["content"])
            details = [e["detail"] for w in [*note.get("windows", []), note] for e in w.get("notes", []) if e.get("detail")]
            put(dict(id=f'a{r["rowid"]}', kind="影音印象", title=note.get("title", ""),
                     at=datetime.fromtimestamp(note["observed_at"], now.tzinfo).isoformat(), text=" · ".join(details)[:360]))
    # Only link photos to verified source IDs, never infer a link from a common date.
    by_id = {r["id"]: r for r in items}
    if _exists(db, "consolidation_batches") and any(k.startswith("m") for k in by_id):
        for row in db.query("""SELECT b.episode_id,b.source_ids FROM consolidation_batches b JOIN episodes e
                ON b.episode_id=e.id AND b.world_id=e.world_id WHERE b.world_id=? AND e.day>=? AND e.day<?
                AND e.archived=0 AND b.status='complete'""", (world, lo, hi)):
            key = f'e{row["episode_id"]}'
            if key not in by_id:
                continue
            for msg in json.loads(row["source_ids"]):
                source = by_id.get(f'm{msg}')
                if source:
                    source["memory"] = by_id[key]["title"]
                    source["packet"] = key
    groups = {}
    for mark in notes.values():
        if mark.get("group") and mark.get("month") and not mark.get("hidden"):
            groups.setdefault(mark["group"], set()).add(mark["month"])
    return dict(month=lo[:7], today=now.date().isoformat(), items=sorted(items, key=lambda x: x["at"], reverse=True),
                groups={k: sorted(v) for k, v in groups.items()}, enabled=not db.get_meta("album-off:" + world))


def annotate(stack, now, change):
    with stack.db.write():
        if change.op == "enabled":
            stack.db.set_meta("album-off:" + stack.world_id, "" if change.enabled else "1")
            return
        row = next((r for r in calendar(stack, now, change.month)["items"] if r["id"] == change.id), None)
        if not row or row["revision"] != change.revision:
            raise ValueError("记录已经变化，请刷新后重试")
        notes = annotations(stack)
        entry = notes.setdefault(change.id, {})
        if change.op == "group":
            entry["group"] = change.group.strip()
        else:
            entry[change.op] = change.enabled
        entry.update(month=row["at"][:7], revision=change.revision + 1)
        _save(stack, notes)


def options(stack, now, conversation):
    if not conversation or stack.db.get_meta("album-off:" + stack.world_id):
        return []
    marks = annotations(stack)
    recent, older = [], []
    # The model sees at most two cues. No original attachment, private image or external URL.
    ordinal = now.date().toordinal()
    selected = [int(k[1:]) for k, v in marks.items() if k.startswith("m") and k[1:].isdigit()
                and not v.get("hidden") and (v.get("favorite") or v.get("kept"))]
    if selected:
        offset = ordinal % len(selected)
        selected = (selected[offset:] + selected[:offset])[:12]
    pictures = {r["id"]: r for r in _photos(stack, 0, now.timestamp(), now.tzinfo, conversation, ids=selected)}
    for row in _photos(stack, 0, now.timestamp(), now.tzinfo, conversation, 100):
        pictures[row["id"]] = row
    for row in pictures.values():
        mark = marks.get(row["id"], {})
        if mark.get("hidden") or mark.get("last", 0) > now.timestamp() - 7 * 86400:
            continue
        caption = row["text"].strip()
        if not caption or "未取得可靠" in caption or "没看清" in caption:
            continue
        aged = row["at"][:10] < (now.date() - timedelta(days=2)).isoformat()
        if aged and not (mark.get("favorite", row["joint"]) or mark.get("kept")):
            continue
        if not aged and "kept" in mark:
            continue
        (older if aged else recent).append(dict(id=row["id"], day=row["at"][:10], cue=caption[:110],
                                                op="album_recall" if aged else "album_keep"))
    return recent[:1] + ([older[ordinal % len(older)]] if older else [])


def remember(stack, now, conversation, cue, reflection, *, shared=False):
    if not isinstance(reflection, str) or not reflection.strip():
        return False
    with stack.db.write():
        if cue not in options(stack, now, conversation):
            return False
        notes = annotations(stack)
        mark = notes.setdefault(cue["id"], {})
        if not shared:
            mark.update(kept=True, thought=reflection.strip()[:120])
        mark.update(last=now.timestamp(),
                    month=cue["day"][:7], revision=mark.get("revision", 0) + 1)
        _save(stack, notes)
        return True
