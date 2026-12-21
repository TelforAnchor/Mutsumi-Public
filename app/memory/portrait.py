"""用户形象/态度快照。

她不是每轮都重新"想一遍"用户，而是把最近确认的画像、最近的情景、
此刻的态度和关键词收成一个 100–200 字的印象块，固定注入。
快照 24 小时更新一次；每日保养时强制刷新。
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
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
        if not self._current_note(str(data.get("summary") or "")) or (
            data.get("recent") and not self._current_note(str(data["recent"]))
        ):
            return None
        return Portrait(
            summary=str(data.get("summary") or ""),
            attitude=str(data.get("attitude") or ""),
            keywords=str(data.get("keywords") or ""),
            recent=str(data.get("recent") or ""),
            updated_at=str(data.get("updated_at") or ""),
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
        from dataclasses import asdict
        self.db.set_meta(self.key, json.dumps(asdict(portrait), ensure_ascii=False))

    async def reflect(self, models, *, force: bool = False) -> Portrait:
        """模型有新证据时低频更新；失败沿用已有快照，不覆盖手工字段。"""
        self.db.set_meta(self.key + ":error", "")
        current = self.load()
        if current is not None and not force and not current.stale:
            return current
        claims = self.profile.claims(status="confirmed", limit=30)
        episodes = self.store.recent_episodes(limit=8)
        evidence = {
            "claims": [c.text for c in claims],
            "episodes": [{"id": e.id, "summary": e.summary} for e in episodes],
        }
        digest = hashlib.sha256(json.dumps(evidence, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
        if not force and self.db.get_meta(self.key + ":input") == digest:
            return current or self.refresh(persist=False)
        if not models.is_available("summarize") or not (claims or episodes):
            return current or self.refresh(persist=False)
        state = self.state.get()
        try:
            result = await models.chat(
                "summarize",
                [
                    {
                        "role": "system",
                        "content": "根据提供的共同经历和已确认信息，形成若叶睦对用户当前的认识。"
                        "只输出JSON: summary(100到200字)、attitude(最多60字)、keywords(逗号分隔，最多5项)。"
                        "区分事实与印象，不把一次行为归为永久性格，不凭空升级亲密关系，不自我重复证明。"
                        "只写稳定印象，不写临时近况。普通日常不强行戏剧化。",
                    },
                    {
                        "role": "user",
                        "content": json.dumps(
                            {
                                **evidence,
                                "current_attitude": state.attitude,
                            },
                            ensure_ascii=False,
                        ),
                    },
                ],
                json_mode=True,
                temperature=0.3,
            )
            raw = result.text.strip()
            start, end = raw.find("{"), raw.rfind("}")
            data = json.loads(raw[start:end + 1])
            summary = str(data.get("summary") or "").strip()
            if not 100 <= len(summary) <= 200:
                self.db.set_meta(self.key + ":error", "模型印象长度不在100到200字范围，已保留旧结果")
                return current or self.refresh(persist=False)
            portrait = Portrait(
                summary=summary,
                attitude=str(data.get("attitude") or "")[:60],
                keywords=str(data.get("keywords") or "")[:100],
                recent="",
                updated_at=datetime.now().isoformat(timespec="seconds"),
            )
            with self.db.write():
                if any((fresh := self.store.get_episode(e.id)) is None or fresh.summary != e.summary
                       for e in episodes):
                    return self.load() or self.refresh(persist=False)
                # 手工设定和模型调用期间发生的编辑优先。
                pinned = set(json.loads(self.db.get_meta(self.key + ":manual") or "[]"))
                latest = self.state.get()
                changes = {}
                for target, value in (("attitude", portrait.attitude), ("keywords", portrait.keywords)):
                    if target not in pinned and getattr(latest, target) == getattr(state, target) and value:
                        changes[target] = value
                if changes:
                    latest = self.state.patch(**changes)
                portrait.attitude = latest.attitude
                portrait.keywords = latest.keywords
                portrait.recent = self._current_note(latest.recent_note)
                history = json.loads(self.db.get_meta(self.key + ":history") or "[]")
                if current:
                    from dataclasses import asdict
                    history.append(asdict(current))
                self.db.set_meta(self.key + ":history", json.dumps(history[-12:], ensure_ascii=False))
                self._save(portrait)
                self.db.set_meta(self.key + ":input", digest)
                self.db.set_meta(self.key + ":source_ids", json.dumps([e.id for e in episodes]))
            return portrait
        except Exception as exc:
            self.db.set_meta(self.key + ":error", f"{type(exc).__name__}: {exc}"[:200])
            from app.core.logging import get_logger
            get_logger("portrait").warning("用户印象复盘失败，保留已有结果", exc_info=True)
            return current or self.refresh(persist=False)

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
