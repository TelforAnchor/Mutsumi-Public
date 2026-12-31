"""Editable portrait snapshots. Only attributed observations may re-enter conversation."""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta

from app.memory.db import Database
from app.memory.profile import ProfileStore
from app.memory.state import StateStore
from app.memory.store import MemoryStore

META_PREFIX = "portrait:"
MAX_AGE = timedelta(hours=24)
MAX_SUMMARY = 200


@dataclass
class Portrait:
    summary: str = ""
    attitude: str = ""
    keywords: str = ""
    recent: str = ""
    updated_at: str = ""
    observations: list[dict] = field(default_factory=list)
    through: int = 0

    @property
    def stale(self) -> bool:
        if not self.updated_at:
            return True
        try:
            return datetime.now() - datetime.fromisoformat(self.updated_at) > MAX_AGE
        except ValueError:
            return True


class PortraitStore:
    def __init__(
        self,
        db: Database,
        world_id: str,
        store: MemoryStore,
        profile: ProfileStore,
        state: StateStore,
    ) -> None:
        self.db = db
        self.world_id = world_id
        self.store = store
        self.profile = profile
        self.state = state

    @property
    def key(self) -> str:
        return f"{META_PREFIX}{self.world_id}"

    def load(self) -> Portrait | None:
        raw = self.db.get_meta(self.key)
        if not raw:
            return None
        try:
            data = json.loads(raw)
        except (TypeError, ValueError):
            return None
        if not isinstance(data, dict):
            return None
        if (not data.get("through") and not self._current_note(str(data.get("summary") or ""))) or (
            data.get("recent") and not self._current_note(str(data["recent"]))
        ):
            return None
        return Portrait(
            summary=str(data.get("summary") or ""),
            attitude=str(data.get("attitude") or ""),
            keywords=str(data.get("keywords") or ""),
            recent=str(data.get("recent") or ""),
            updated_at=str(data.get("updated_at") or ""),
            observations=data.get("observations") or [],
            through=int(data.get("through") or 0),
        )

    def _current_note(self, note):
        from app.memory.temporal import epoch, visible_for_prompt

        if note and any(
            c.text and (c.text in note or note in c.text) and not visible_for_prompt(c, epoch())
            for c in self.profile.claims(category="recent", include_superseded=True, limit=-1)
        ):
            return ""
        return note

    def refresh(self, *, force: bool = False, persist: bool = True) -> Portrait:
        current = self.load()
        if not force and current is not None and not current.stale and current.summary:
            return current

        state = self.state.get()
        claims = self.profile.claims(status="confirmed", limit=80)

        stable = [
            claim.text.strip()
            for claim in claims
            if claim.text.strip() and claim.category in ("stable", "habit", "relationship")
        ][:3]
        recent = self._current_note((state.recent_note or "").strip())
        keywords: list[str] = []
        for claim in claims:
            key = claim.slot_key.strip()
            if key and key not in keywords:
                keywords.append(key)
        if state.keywords:
            keywords = [part.strip() for part in state.keywords.replace("，", ",").split(",") if part.strip()] + keywords
        keywords = list(dict.fromkeys(keywords))[:5]
        attitude = (state.attitude or "在意").strip()

        impression = "；".join(stable) or "他说的话不多，但你一直有在听"
        pieces = [f"你心里的他：{impression}。"]
        if recent:
            pieces.append(f"最近你注意到：{recent[:60]}。")
        pieces.append(f"你对他{attitude}，在意的是{'、'.join(keywords) if keywords else '他日常里的小事'}。")
        summary = "".join(pieces)
        if len(summary) < 100:
            summary += "这些印象来自你们最近的实际相处，不用急着下结论，也别把它当成台词背出来。"
        if len(summary) < 100:
            summary += "你只是在心里这样认识他，不需要每轮都把这些话说出口。"
        summary = (summary[:MAX_SUMMARY - 1].rstrip("，。；") + "。")[:MAX_SUMMARY]

        portrait = Portrait(
            summary=summary,
            attitude=attitude,
            keywords="、".join(keywords),
            recent=recent[:80],
            updated_at=datetime.now().isoformat(timespec="seconds"),
        )
        if persist:
            self._save(portrait)
        return portrait

    def _save(self, portrait: Portrait) -> None:
        self.db.set_meta(self.key, json.dumps(asdict(portrait), ensure_ascii=False))

    async def reflect(self, models, *, force=False, now=None, automatic=False) -> Portrait:
        """Read primary evidence, never the previous impression or its derived attitude."""
        from app.memory import impression
        from app.llm.output import _extract_json_object
        from app.memory.temporal import LOCAL

        now = now or datetime.now(LOCAL)
        before = self.db.get_meta(self.key)
        manual = self.db.get_meta(self.key + ":manual")
        current = self.load()
        fallback = current or self.refresh(persist=False)
        messages = impression.sources(self.store, now)
        if not force and current and current.through:
            new = sum(m["message_id"] > current.through for m in messages)
            try:
                last = datetime.fromisoformat(current.updated_at)
                elapsed = now.timestamp() - (last if last.tzinfo else last.replace(tzinfo=LOCAL)).timestamp()
            except ValueError:
                elapsed = MAX_AGE.total_seconds()
            if not new or elapsed < 6 * 3600 or (new < 8 and elapsed < MAX_AGE.total_seconds()):
                return current
        # Old installations with episodes but no available raw conversation can still display a review.
        episodes = [] if messages or self.store.most_recent_conversation() else self.store.recent_episodes(limit=8)
        evidence = messages or [{"id": e.id, "summary": e.summary} for e in episodes]
        if not models.is_available("summarize") or not evidence:
            if force:
                self.db.set_meta(self.key + ":error", "暂无可复盘的原话，或归纳模型未配置")
            return fallback
        digest = hashlib.sha256(json.dumps(evidence, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
        if not force and self.db.get_meta(self.key + ":input") == digest:
            return fallback
        state = self.state.get()
        try:
            instruction = impression.PROMPT if messages else (
                '根据共同经历写简短的主观印象。返回 JSON 含 summary（100至200字完整句）、attitude 和 keywords。')
            result = await models.chat("summarize", [
                {"role": "system", "content": instruction},
                {"role": "user", "content": json.dumps(evidence, ensure_ascii=False)},
            ], json_mode=True, temperature=0.3, max_tokens=1800)
            data = json.loads(_extract_json_object(result.text) or "{}")
            items = impression.observations(data, messages) if messages else []
            if items:
                approved = await impression.check(models, items, messages)
                if len(approved) != len(items):
                    data.pop("attitude", None)
                    data.pop("keywords", None)
                items = approved
            summary = "".join(i["text"] for i in items) if messages else str(data.get("summary") or "").strip()
            if not messages and (not 100 <= len(summary) <= MAX_SUMMARY or not summary.endswith(("。", "！", "."))):
                raise ValueError("旧版印象不完整")
            portrait = Portrait(
                summary=summary, observations=items, through=messages[-1]["message_id"] if messages else 0,
                attitude=str(data.get("attitude") or "")[:60] if summary else "",
                keywords=str(data.get("keywords") or "")[:100] if summary else "",
                updated_at=now.astimezone(LOCAL).replace(tzinfo=None).isoformat(timespec="seconds"),
            )
            with self.db.write():
                if before != self.db.get_meta(self.key) or manual != self.db.get_meta(self.key + ":manual"):
                    return self.load() or fallback
                if any((fresh := self.store.get_episode(e.id)) is None or fresh.summary != e.summary or fresh.archived
                       for e in episodes):
                    raise ValueError("依据已更新")
                for item in items:
                    row = self.db.query_one("SELECT content,meta_json FROM messages WHERE world_id=? AND id=? AND role='user'",
                                            (self.world_id, item["message_id"]))
                    if not row or item["quote"] not in impression._raw(row):
                        raise ValueError("原话已更新")
                latest = self.state.get()
                pinned = set() if automatic else set(json.loads(manual or "[]"))
                changes = {}
                for target, value in (("attitude", portrait.attitude), ("keywords", portrait.keywords)):
                    if target not in pinned and getattr(latest, target) == getattr(state, target):
                        changes[target] = value
                if changes:
                    latest = self.state.patch(**changes)
                portrait.attitude = latest.attitude
                portrait.keywords = latest.keywords
                portrait.recent = self._current_note(latest.recent_note) if "recent_note" in pinned or not messages else ""
                history = json.loads(self.db.get_meta(self.key + ":history") or "[]")
                if current:
                    history.append(asdict(current))
                self.db.set_meta(self.key + ":history", json.dumps(history[-12:], ensure_ascii=False))
                self._save(portrait)
                if automatic:
                    self.db.set_meta(self.key + ":manual", "[]")
                self.db.set_meta(self.key + ":input", digest)
                self.db.set_meta(self.key + ":source_ids", json.dumps([e.id for e in episodes]))
                self.db.set_meta(self.key + ":error", "")
            return portrait
        except Exception as exc:
            self.db.set_meta(self.key + ":error", f"{type(exc).__name__} · 印象未通过核对或模型不可用，沿用原记录")
            return fallback

    def render(self) -> str:
        try:
            portrait = self.load() or self.refresh(persist=False)
        except Exception:  # noqa: BLE001 - 形象块是附加信息
            return ""
        if not portrait.summary:
            return ""
        lines = [f"【你心里的他】\n{portrait.summary}"]
        extra = []
        if portrait.attitude:
            extra.append(f"态度：{portrait.attitude}")
        if portrait.keywords:
            extra.append(f"关键词：{portrait.keywords}")
        if extra:
            lines.append("【你对他的态度】" + "；".join(extra))
        return "\n".join(lines)
