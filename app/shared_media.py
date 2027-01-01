"""Conversation-scoped notes for shared links and attachments. Never store playback URLs."""

from __future__ import annotations

import asyncio
import json
import re
import time
import unicodedata
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

from app.core.logging import get_logger
from app.omni_media import perceive, timestamps
from app.qq.models import real_text
from app.qq.shares import LINK, MediaUnavailable, acquire, canonical, from_segment

log = get_logger("shared_media")
REPLAY = re.compile(r"再听一遍|重新听|重听|重看|再看一遍|重新看|再听一次|再看一次")
INSPECT = re.compile(r"回看|仔细听|仔细看|听清|看清|再听|再看|是哪种乐器|什么乐器|哪个镜头")


_VERSION = re.compile(
    r"现场|录音(?:室)?版|原版|演奏版|翻奏|演唱版|翻唱|重制版|伴奏版|钢琴版|纯音乐版|"
    r"(?<![a-z])(?:live|remaster(?:ed)?|cover|acoustic|studio version)(?![a-z])"
)


def work_title(title):
    title = unicodedata.normalize("NFKC", title).casefold().strip()
    title = re.sub(r"\.(mp3|wav|m4a|flac|ogg|mp4|mov|webm|mkv)$", "", title)
    # Only strip explicit version labels. Movement and section numbers identify different works.
    def version(match):
        label = match[1].strip()
        if re.search(r"乐章|第.{1,4}[幕部曲节章]|movement|(?:^|\s)(?:part|act|vol)\b", label):
            return match[0]
        return "" if _VERSION.search(label) else match[0]

    title = re.sub(r"[(【\[]([^()【】\[\]]*)[)】\]]", version, title)
    # Unbracketed suffixes require an explicit delimiter and a complete version label.
    title = re.sub(r"(?:\s+|\s*[-–—_]\s*)(?:现场版?|录音室版|原版|翻唱版?|翻奏版?|伴奏版|钢琴版|纯音乐版|演奏版|live(?: version)?|cover|remaster(?:ed)?(?: \d{4})?)$", "", title)
    return re.sub(r"[\s·]+", "", title)


def stamp(value):
    sec = int(value)
    return f"{sec // 60:02d}:{sec % 60:02d}"


def render(note, marks, preference=""):
    entries = note["notes"]
    if len(marks) > 1 and marks[-1] > marks[0]:
        inside = [n for n in entries if marks[0] <= n["second"] < marks[-1]]
        entries = inside if len(inside) <= 6 else [inside[round(i * (len(inside) - 1) / 5)] for i in range(6)]
    elif marks:
        entries = sorted(entries, key=lambda n: abs(n["second"] - marks[0]))[:5]
        entries = sorted(entries, key=lambda n: n["second"])
    elif len(entries) > 14:
        entries = [entries[round(i * (len(entries) - 1) / 13)] for i in range(14)]
    scope = note["scope"]
    ranges = note.get("ranges") or [[note["start"], note["end"]]]
    coverage = "、".join(f"{stamp(a)}–{stamp(b)}" for a, b in ranges)
    lines = [
        f"分享《{note['title']}》｜{scope}；实际感知{note['kind']} {coverage}。"
        + note.get("scene_search", "")
    ]
    if marks and len(marks) > 1 and marks[-1] > marks[0]:
        lines.append(f"他指的是 {stamp(marks[0])}–{stamp(marks[-1])}。")
        if not entries:
            lines.append("这段没有可定位的观察；不要借用其他段落的细节。")
    if marks and marks[0] >= note["duration"]:
        lines.append("指定位置超出了这次取得的音频或视频。")
    if note.get("missed"):
        lines.append("部分片段未成功感知；只采用实际覆盖范围。")
    lines.extend(f"约 {stamp(item['second'])} {item['detail']}" for item in entries)
    lines.append(
        "以上是媒体观察素材。依当下人设挑一处在意的细节，或只回应他的心意；他追问时再展开。只谈标出的范围，时间点是近似值。"
        "翻笔记不算又播放了一遍；没有播放操作的记录，不虚构拖动进度或反复收听的动作。"
    )
    if preference:
        lines.append("媒体细节的表达偏好（服从核心人设和上述观察范围）：" + preference)
    for item in note.get("related", []):
        lines.append(f"以前的独立印象（{item['relation']}）《{item['title']}》：{item['impression']}。仅作联想，这条观察属于上次听看的版本。")
    return "\n".join(lines)


class SharedMedia:
    bili_bridge = None

    def __init__(self, settings, db, usage, world):
        from app.media_originals import MediaOriginals
        self.settings, self.db, self.usage, self.world = settings, db, usage, world
        self.originals = MediaOriginals(db)
        self.originals.prune()
        db.execute(
            "CREATE TABLE IF NOT EXISTS shared_media_notes (world TEXT,conversation TEXT,message_id INTEGER,"
            "item INTEGER,page TEXT,content TEXT,PRIMARY KEY(world,conversation,message_id,item))"
        )

    async def compose(self, message, client):
        items = []
        for seg in message.segments:
            mid = seg.source_message_id or message.message_id
            for share in from_segment(seg):
                items.append((mid, share))
        focus = LINK.sub("", real_text(message.text)).strip()
        marks = timestamps(focus)
        if not items:
            quote = (getattr(message, "companion_meta", None) or {}).get("quote") or {}
            if quote.get("kind") == "message":
                # A quote selects its own recording, never the most recent unrelated share.
                try:
                    quoted = UUID(str(quote.get("id"))).int % (2**61) + 2**61
                except ValueError:
                    return ""
                return await self._follow(message, client, focus, marks, quoted=quoted)
            if not (
                message.reply_to
                or REPLAY.search(focus)
                or (
                    marks
                    and re.fullmatch(r"[第从\s\d:：分秒钟至到~～—–-]+(?:那里|那段|那一段)?(?:呢)?[？?。！!]*", focus)
                )
                or (
                    marks and re.search(r"交响|乐章|乐曲|副歌|音乐|这首|这段|旋律|鼓声|铜管|弦乐|镜头|视频|片段|听听", focus)
                )
                or re.search(
                    r"\d+[:：]\d\d\s*(?:那|处|听|看)|第\s*\d+\s*(?:分|秒)|刚才.*(?:歌|视频|片段)|那首歌|那个视频|这首歌|刚才.*(?:鼓|琴|旋律|镜头)",
                    focus,
                )
            ):
                return ""
            return await self._follow(message, client, focus, marks)
        results = []
        indices = {}
        for mid, share in items:
            index = indices.get(mid, 0)
            indices[mid] = index + 1
            target = focus
            if len(items) > 1 and (share.file or {}).get("companion_media"):
                target = " ".join(seg.data.get("text", "") for seg in message.segments
                                  if seg.type == "text" and seg.source_message_id == mid)
            results.append(await self._read(share, client, message.conversation_id, mid, index, target,
                                            timestamps(target) if target != focus else marks))
        return "\n".join(results)

    async def _follow(self, message, client, focus, marks, *, quoted=None):
        sql = "SELECT * FROM shared_media_notes WHERE world=? AND conversation=?"
        args = [self.world, message.conversation_id]
        if quoted or message.reply_to:
            sql += " AND message_id=?"
            args.append(quoted or message.reply_to)
        row = self.db.query_one(sql + " ORDER BY rowid DESC LIMIT 1", args)
        if not row:
            return ""
        note = json.loads(row["content"])
        replay = bool(REPLAY.search(focus))
        detailed = replay or bool(INSPECT.search(focus))
        if message.message_id in note.get("review_ids", []):
            return render(note, marks, self.settings.omni_reply_focus)
        for window in [note, *reversed(note.get("windows", []))]:
            if (
                marks and not detailed
                and any(
                    a <= marks[0] < b and (len(marks) == 1 or marks[-1] <= b)
                    for a, b in window.get("ranges", [[window["start"], window["end"]]])
                )
                and any(
                    (marks[0] <= e["second"] < marks[-1])
                    if len(marks) > 1 and marks[-1] > marks[0]
                    else abs(e["second"] - marks[0]) <= self.settings.omni_note_reuse_seconds
                    for e in window["notes"]
                )
            ):
                return render(window, marks, self.settings.omni_reply_focus)
        if not marks and not detailed:
            return render(note, marks, self.settings.omni_reply_focus)
        if marks and marks[0] >= note["duration"] and "试听" in note["scope"]:
            return "指定位置超出了收到的试听。" + render(note, marks, self.settings.omni_reply_focus)
        source_path=self.originals.get(note.get("digest"))
        if source_path is None:
            return "原件已经无法回看。根据当时留下的印象回答；没有记录的细节可以说记不清。\n"+render(note,marks,self.settings.omni_reply_focus)
        from app.qq.shares import Share
        return await self._read(
            Share(note.get("original_kind","audio"),note["title"],row["page"] or ""),
            client,
            message.conversation_id,
            row["message_id"],
            row["item"],
            focus,
            marks,
            revisit=True, cached=(source_path,note), review_id=message.message_id, renew=replay,
        )

    async def observe(self, share, client, focus, *, revisit=False, cached=None, retain_original=True):
        with TemporaryDirectory(prefix="mutsumi-share-") as tmp:
            work = Path(tmp)
            audio_only = bool(re.search("只听|只要音频|只听音轨", focus))
            source = "附件" if share.file else "平台直读"
            attachment = (share.file or {}).get("companion_media")
            if attachment:
                path = self.originals.get(attachment)
                if path is None:
                    raise MediaUnavailable("这份附件已过保留期或原件不可用")
                source = "伴侣上传"
                kind = share.file.get("media_kind")
                if kind not in ("audio", "video"):
                    raise MediaUnavailable("未能确认实际媒体类型")
                scope, total, title = "附件", 0, share.title
            elif cached:
                source = "保留期内回看"
                path, prior=cached
                kind,scope,total,title=prior["original_kind"],prior["scope"],0,prior["title"]
            else:
                try:
                    path, kind, scope, total, title = await acquire(
                        share, work, client, self.settings, audio_only=audio_only
                    )
                except MediaUnavailable as exc:
                    from clients.sync.bili import public_page
                    page = public_page(share.page)
                    if (not page or not self.bili_bridge or not self.settings.bili_pc_fallback
                            or not self.settings.omni_shares_enabled or share.file is not None):
                        raise
                    try:
                        path, kind, scope, total, title = await self.bili_bridge.request(page, work, audio_only)
                        source = "配对电脑回传"
                    except TimeoutError as error:
                        raise MediaUnavailable(f"{exc}。电脑读取或回传超时") from error
                    except ValueError as error:
                        raise MediaUnavailable(f"{exc}。{error}") from error
            if not timestamps(focus) and share.page:
                t = parse_qs(urlsplit(share.page).query).get("t", [""])[0]
                if t.isdigit():
                    focus += f" 第{t}秒"
            note = await perceive(
                self.settings,
                self.usage,
                path,
                work,
                kind=kind,
                focus=focus,
                video_audio_only=audio_only,
                revisit=revisit,
            )
            if scope == "试听" or total and note["duration"] < total - max(2, total * 0.015):
                scope = "试听或不完整片段；时间相对取得的片段"
            elif scope == "平台媒体" and total and abs(total - note["duration"]) <= max(2, total * 0.015):
                scope = "取得完整曲目或视频文件"
            elif scope == "附件":
                scope = "收到的附件"
            else:
                scope = "平台提供的可播放部分，原作完整性未确认"
            if cached:
                scope=prior["scope"]
                note.update(digest=prior["digest"],observed_at=prior.get("observed_at"))
            elif attachment:
                note.update(digest=attachment, observed_at=time.time())
            elif retain_original and Path(path).is_file():
                try:
                    note["digest"] = await asyncio.to_thread(self.originals.store, path, kind)
                except OSError as exc:
                    log.warning("共享影音原件未能保存：%s", type(exc).__name__)
                note["observed_at"] = time.time()
            note["original_kind"]=kind
            note.update(acquired_by=source, scope=scope, title=(title or share.title or "分享的媒体")[:180])
        return note

    def related(self, note, conversation, page, mid, index):
        result = []
        title_key = work_title(note["title"])
        for row in self.db.query(
            "SELECT message_id,item,page,content FROM shared_media_notes WHERE world=? AND conversation=? "
            "AND NOT (message_id=? AND item=?) ORDER BY rowid DESC", (self.world, conversation, mid, index)
        ):
            old = json.loads(row["content"])
            if note.get("digest") and note["digest"] == old.get("digest"):
                relation = "同一份录音或视频"
            elif page and page == row["page"]:
                relation = "同一分享页面"
            elif title_key and title_key not in ("分享的媒体","视频","音频") and work_title(old["title"]) == title_key:
                relation = "作品名相近，版本关系待确认"
            else:
                continue
            if old["notes"]:
                result.append({"relation":relation, "message_id":row["message_id"], "item":row["item"],
                               "title":old["title"], "impression":old["notes"][0]["detail"]})
            if len(result) == 2:
                break
        return result

    async def _read(self, share, client, conversation, mid, index, focus, marks, *, revisit=False,cached=None,review_id=None,renew=False):
        try:
            # Keep older windows if a later follow-up inspects another part.
            prior = self.db.query_one(
                "SELECT content FROM shared_media_notes WHERE world=? AND conversation=? AND message_id=? AND item=?",
                (self.world, conversation, mid, index),
            )
            if prior and not revisit:
                return render(json.loads(prior["content"]),marks,self.settings.omni_reply_focus)
            options={"cached":cached} if cached else {}
            note=await self.observe(share,client,focus,revisit=revisit,**options)
            page = canonical(share.page) if share.page else ""
            if prior:
                old = json.loads(prior["content"])
                note["related"] = old.get("related", [])
                note["review_ids"] = [*old.get("review_ids", []), review_id]
                note["last_reviewed_at"] = time.time()
                windows = old.get("windows", [])
                if (old["start"],old["end"])==(note["start"],note["end"]):
                    seen=set()
                    merged=[]
                    for entry in [*old["notes"],*note["notes"]]:
                        identity=(entry["second"],entry["detail"])
                        if identity not in seen:
                            merged.append(entry)
                            seen.add(identity)
                    note["notes"]=sorted(merged,key=lambda entry:entry["second"])
                else:
                    windows = [*windows, {k: v for k, v in old.items() if k != "windows"}]
                note["windows"] = windows
            else:
                note["related"] = self.related(note, conversation, page, mid, index)
            if renew and note.get("digest"):
                self.originals.renew(note["digest"])
            self.db.execute(
                "INSERT INTO shared_media_notes VALUES(?,?,?,?,?,?) ON CONFLICT(world,conversation,message_id,item) "
                "DO UPDATE SET content=excluded.content,page=excluded.page",
                (
                    self.world,
                    conversation,
                    mid,
                    index,
                    page,
                    json.dumps(note, ensure_ascii=False),
                ),
            )
            log.info(
                "共享媒体验证完成，类型=%s，范围=%s–%s，请求=%d",
                note["kind"],
                stamp(note["start"]),
                stamp(note["end"]),
                len(note["calls"]),
            )
            return render(note, marks, self.settings.omni_reply_focus)
        except Exception as exc:
            reason = str(exc) if isinstance(exc, MediaUnavailable) else "本次媒体识别未完成"
            log.warning("共享媒体未能取得感知结果：%s · %s", type(exc).__name__, reason)
            return (f"收到了《{share.title or '分享的媒体'}》，{reason}，没有成功听到或看到所指内容。"
                    "如实回应实际取得的范围，链接、标题和卡片都不能当成听看证据。")
