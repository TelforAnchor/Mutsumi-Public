"""用户画像：槽位化断言（claim）+ 证据账本。

这一套直接照搬桌宠 2.0 已经跑通的设计（见 docs/PET_SAVE_FORMAT.md）：

  · 同一 slot_key 的新断言会 supersede 旧的——旧的不删除，只标记，
    所以任何一次"改口"都能追溯到具体是哪句话导致的。
  · 每条断言都挂 evidence 账本，回指原话片段，杜绝模型脑补。
  · 压缩得来的一律先是 candidate，重复出现（reinforcement ≥ 2）才转正；
    用户明确说过的直接 confirmed。

没有这套约束，长期记忆迟早会变成一堆自相矛盾的幻觉。
"""

from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from app.core.logging import get_logger
from app.memory import text as T
from app.memory.db import Database
from app.memory.hygiene import SINGLE, SLOTS, canonical, unsupported_home
from app.memory.store import DEFAULT_WORLD
from app.memory.temporal import epoch, infer_temporal_bounds, revise, visible_for_prompt

log = get_logger("memory.profile")

# 类别 → 中文标签，用于 prompt 拼装与后台展示
CATEGORY_LABELS: dict[str, str] = {
    "stable": "稳定的",
    "habit": "习惯",
    "recent": "最近的",
    "relationship": "我们之间",
    "boundary": "边界与雷区",
}
CATEGORY_ORDER: tuple[str, ...] = ("stable", "habit", "recent", "relationship", "boundary")

STATUS_CANDIDATE = "candidate"
STATUS_CONFIRMED = "confirmed"
STATUS_SUPERSEDED = "superseded"
STATUS_FORGOTTEN = "forgotten"

REINFORCE_THRESHOLD = 2


@dataclass
class Claim:
    id: int
    claim_id: str
    category: str
    slot_key: str
    text: str
    persona_scope: str
    status: str
    support_score: int
    dispute_score: int
    first_seen: str
    last_seen: str
    confirmed_reason: str
    superseded_by: str
    pinned: bool = False
    canonical_slot: str = ""
    context_key: str = ""
    temporal_scope: str = ""
    valid_from: int | None = None
    valid_until: int | None = None
    expires_at: int | None = None
    event_at: int | None = None
    recorded_at: int | None = None
    retracted_at: int | None = None
    revision: int = 1
    invalidated_reason: str = ""
    subject_key: str = ""

    @property
    def is_active(self) -> bool:
        return self.status in (STATUS_CONFIRMED, STATUS_CANDIDATE)


@dataclass
class Evidence:
    evidence_id: str
    claim_id: str
    category: str
    slot_key: str
    value: str
    evidence_kind: str
    evidence_quote: str
    source_fingerprint: str
    batch_id: str
    occurred_at: str


@dataclass
class ClaimOutcome:
    claim_id: str
    action: str  # created / reinforced / promoted / superseded / unchanged
    superseded_claim_id: str = ""
    claim: Claim | None = None


@dataclass
class Candidate:
    id: int
    category: str
    slot_key: str
    text: str
    status: str
    reinforcement: int
    first_seen: str
    last_seen: str
    source: str
    evidence: str = ""


@dataclass
class ProfileSnapshot:
    stable: list[Claim] = field(default_factory=list)
    habit: list[Claim] = field(default_factory=list)
    recent: list[Claim] = field(default_factory=list)
    relationship: list[Claim] = field(default_factory=list)
    boundary: list[Claim] = field(default_factory=list)

    def all_claims(self) -> list[Claim]:
        return [*self.stable, *self.habit, *self.recent, *self.relationship, *self.boundary]


def _polarity_conflict(a: str, b: str) -> bool:
    """按谓词比较最近一次表态，保留「以前喜欢，现在不喜欢」中的新结论。"""
    def signs(text: str) -> dict[str, bool]:
        result = {}
        for match in re.finditer(r"(不再|没再|不|没|未)?(喜欢|吃|会|有|想|喝|爱|能|是)", text):
            result[match[2]] = not match[1]
        if "已经" in text or "不再" in text:
            result["持续"] = text.rfind("已经") > text.rfind("不再")
        return result

    left, right = signs(a), signs(b)
    return any(left[key] != right[key] for key in left.keys() & right.keys())


def _similar(a: str, b: str) -> bool:
    """粗粒度相似判断：指纹相同，或 bigram 词元重合度够高。"""
    if not a or not b or _polarity_conflict(a, b):
        return False
    if T.fingerprint(a) == T.fingerprint(b):
        return True
    ta = set(T.tokens(a).split())
    tb = set(T.tokens(b).split())
    if not ta or not tb:
        return False
    intersection = len(ta & tb)
    union = len(ta | tb)
    return intersection / union >= 0.7


class ProfileStore:
    def __init__(self, db: Database, world_id: str = DEFAULT_WORLD) -> None:
        self.db = db
        self.world_id = world_id

    # ================================================================= 写入
    def upsert_claim(
        self,
        *,
        category: str,
        slot_key: str,
        text: str,
        evidence_quote: str = "",
        evidence_kind: str = "explicit",
        persona_scope: str = "shared",
        batch_id: str = "",
        source_fingerprint: str = "",
        message_id: int | None = None,
        anchor_now=None,
        context_key: str = "",
        subject_key: str = "",
    ) -> ClaimOutcome:
        category = category if category in CATEGORY_LABELS else "stable"
        slot_key = T.normalize(slot_key) or "未分类"
        cleaned = T.truncate(T.normalize(text), 400)
        if not cleaned:
            return ClaimOutcome(claim_id="", action="unchanged")

        if evidence_quote and unsupported_home(cleaned, evidence_quote):
            return ClaimOutcome(claim_id="", action="unchanged")
        slot = canonical(slot_key, category)
        explicit = evidence_kind == "explicit"
        stamp = epoch()
        now = datetime.now().isoformat(timespec="seconds")
        bounds = infer_temporal_bounds(
            category, slot_key, cleaned, anchor_now=stamp if anchor_now is None else anchor_now
        )
        source = dict(
            message_id=message_id, quote=evidence_quote, hash=source_fingerprint, type=evidence_kind
        )
        with self.db.write():
            aliases = SLOTS.get(slot, (slot_key,))
            rows = self.db.query(
                "SELECT * FROM claims WHERE world_id=? AND persona_scope=? AND status IN ('confirmed','candidate') AND retracted_at IS NULL AND (canonical_slot=? OR slot_key IN ("
                + ",".join("?" * len(aliases))
                + ")) ORDER BY id DESC",
                (self.world_id, persona_scope, slot, *aliases),
            )
            rows = [
                r
                for r in rows
                if slot in SINGLE
                or (
                    r["category"] == category
                    and r["context_key"] == context_key
                    and r["subject_key"] == subject_key
                )
            ]
            multi = slot.startswith(("address.", "interaction.", "boundary.", "location.")) or any(
                word in slot for word in ("偏好", "兴趣", "爱好")
            )
            same = next(
                (
                    r
                    for r in rows
                    if (r["text"] == cleaned if multi or slot in SINGLE else _similar(r["text"], cleaned))
                    and visible_for_prompt(r, stamp)
                ),
                None,
            )
            if message_id is not None and (not multi or not explicit or same):
                prior = self.db.query_one(
                    "SELECT c.claim_id FROM memory_sources s JOIN claims c ON c.id=cast(s.item_id as integer) "
                    "AND c.world_id=s.world_id WHERE s.kind='claim' AND s.world_id=? AND s.message_id=? "
                    "AND c.slot_key=? AND (?=0 OR c.text=?)",
                    (self.world_id, message_id, slot_key, int(multi and explicit), cleaned),
                )
                if prior:
                    return ClaimOutcome(claim_id=prior[0], action="unchanged", claim=self.get_claim(prior[0]))
            conflicts = [r for r in rows if not multi and r != same and visible_for_prompt(r, stamp)
                         and (r["status"] == STATUS_CONFIRMED or r["pinned"])]
            if any(r["pinned"] for r in conflicts):
                # A later statement needs manual resolution before displacing a pinned value.
                explicit = False
            claim_id = same["claim_id"] if same else T.new_id("claim")
            replaced = ""
            for r in rows:
                if multi or r == same or r["pinned"] or (not explicit and (same or r["status"] == "confirmed")):
                    continue
                replaced = replaced or r["claim_id"]
                revise(
                    self.db,
                    "claim",
                    r["id"],
                    dict(
                        status="superseded",
                        superseded_by=claim_id,
                        retracted_at=stamp,
                        invalidated_reason="superseded",
                    ),
                    reason="superseded",
                    batch=batch_id,
                )
            if same:
                key = same["id"]
                support = same["support_score"] + 1
                promote = same["status"] == "candidate" and (
                    explicit or (not conflicts and not same["dispute_score"] and support >= REINFORCE_THRESHOLD)
                )
                bounds.update(last_seen=now, support_score=support)
                if same["valid_from"] is not None:
                    bounds["valid_from"] = same["valid_from"]
                if promote:
                    bounds.update(
                        status="confirmed",
                        confirmed_reason="explicit_user_statement" if explicit else "reinforced",
                    )
                action = "promoted" if promote else "reinforced"
            else:
                key = self.db.execute(
                    "INSERT INTO claims(world_id,claim_id,category,slot_key,text,persona_scope,status,support_score,dispute_score,first_seen,last_seen,confirmed_reason,superseded_by,pinned) VALUES(?,?,?,?,?,?,?,1,0,?,?,?,'',0)",
                    (
                        self.world_id,
                        claim_id,
                        category,
                        slot_key,
                        cleaned,
                        persona_scope,
                        "confirmed" if explicit else "candidate",
                        now,
                        now,
                        "explicit_user_statement" if explicit else "compression",
                    ),
                ).lastrowid
                action = "superseded" if replaced else "created"
            bounds.update(canonical_slot=slot, context_key=context_key, subject_key=subject_key)
            revise(
                self.db,
                "claim",
                key,
                bounds,
                now=stamp,
                new=same is None,
                reason=action,
                batch=batch_id,
                source=source,
            )
            self._append_evidence(
                claim_id,
                category,
                slot_key,
                cleaned,
                evidence_kind,
                evidence_quote,
                batch_id,
                source_fingerprint,
                now,
                persona_scope,
            )
            self.db.bump_revision()
            return ClaimOutcome(
                claim_id=claim_id, action=action, superseded_claim_id=replaced, claim=self.get_claim(claim_id)
            )

    def _append_evidence(
        self,
        claim_id: str,
        category: str,
        slot_key: str,
        value: str,
        evidence_kind: str,
        quote: str,
        batch_id: str,
        source_fingerprint: str,
        occurred_at: str,
        persona_scope: str,
    ) -> None:
        self.db.execute(
            "INSERT OR IGNORE INTO evidence"
            "(world_id, evidence_id, claim_id, category, slot_key, value, persona_scope,"
            " evidence_kind, evidence_quote, source_fingerprint, batch_id, occurred_at)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                self.world_id,
                T.new_id("ev"),
                claim_id,
                category,
                slot_key,
                T.truncate(value, 400),
                persona_scope,
                evidence_kind,
                T.truncate(quote, 400),
                source_fingerprint,
                batch_id,
                occurred_at,
            ),
        )

    # ================================================================= 读
    def claims(
        self,
        *,
        category: str | None = None,
        status: str | None = None,
        include_superseded: bool = False,
        include_expired: bool = False,
        limit: int = 500,
    ) -> list[Claim]:
        clauses = ["world_id = ?"]
        params: list[Any] = [self.world_id]
        if category:
            clauses.append("category = ?")
            params.append(category)
        if status:
            clauses.append("status = ?")
            params.append(status)
        elif not include_superseded:
            clauses.append("status IN ('confirmed','candidate')")
        params.append(-1)

        rows = self.db.query(
            f"SELECT * FROM claims WHERE {' AND '.join(clauses)}"
            " ORDER BY pinned DESC, support_score DESC, last_seen DESC LIMIT ?",
            params,
        )
        stamp = epoch()
        return [
            self._row_to_claim(row)
            for row in rows
            if include_expired
            or include_superseded
            or status in ("forgotten", "superseded")
            or visible_for_prompt(row, stamp)
        ][: limit if limit >= 0 else None]

    def recognition_candidates(self, cue=""):
        """Filter before materializing claims. No ranking cutoff or wall-clock expiry here."""
        query = ("SELECT * FROM claims WHERE world_id=? AND status='confirmed' AND dispute_score=0 "
                 "AND category IN ('stable','boundary','relationship') AND length(text)<=100 "
                 "AND COALESCE(context_key,'')='' AND COALESCE(subject_key,'') IN ('','user','me')")
        args = [self.world_id]
        if cue:
            query += " AND (instr(lower(text),lower(?)) OR (length(slot_key)>=3 AND instr(?,slot_key)))"
            args.extend([cue, cue])
        else:
            query += " AND category!='relationship' AND (pinned OR confirmed_reason='explicit_user_statement')"
        from app.memory.cognition import overrides
        hidden = overrides(self)
        for row in self.db.query(query, args):
            if f"claim:{row['id']}" not in hidden:
                yield self._row_to_claim(row)

    def get_claim(self, claim_id: str) -> Claim | None:
        row = self.db.query_one(
            "SELECT * FROM claims WHERE world_id = ? AND claim_id = ?", (self.world_id, claim_id)
        )
        return self._row_to_claim(row) if row else None

    def _active_claim_for_slot(self, category: str, slot_key: str, persona_scope: str) -> Claim | None:
        rows = self.db.query(
            "SELECT * FROM claims WHERE world_id=? AND category=? AND (slot_key=? OR canonical_slot=?)"
            " AND persona_scope=? AND status='confirmed' ORDER BY pinned DESC, last_seen DESC",
            (self.world_id, category, slot_key, canonical(slot_key, category), persona_scope),
        )
        now = epoch()
        return next((self._row_to_claim(r) for r in rows if visible_for_prompt(r, now)), None)

    def evidence_for(self, claim_id: str, limit: int = 20) -> list[Evidence]:
        rows = self.db.query(
            "SELECT * FROM evidence WHERE world_id = ? AND claim_id = ? ORDER BY occurred_at DESC LIMIT ?",
            (self.world_id, claim_id, limit),
        )
        return [
            Evidence(
                evidence_id=row["evidence_id"],
                claim_id=row["claim_id"],
                category=row["category"],
                slot_key=row["slot_key"],
                value=row["value"],
                evidence_kind=row["evidence_kind"],
                evidence_quote=row["evidence_quote"],
                source_fingerprint=row["source_fingerprint"],
                batch_id=row["batch_id"],
                occurred_at=row["occurred_at"],
            )
            for row in rows
        ]

    def snapshot(self, *, include_candidates: bool = True) -> ProfileSnapshot:
        snapshot = ProfileSnapshot()
        for claim in self.claims(status=STATUS_CONFIRMED, limit=800):
            bucket = getattr(snapshot, claim.category, None)
            if bucket is not None:
                bucket.append(claim)
        if include_candidates:
            for claim in self.claims(status=STATUS_CANDIDATE, limit=200):
                bucket = getattr(snapshot, claim.category, None)
                if bucket is not None:
                    bucket.append(claim)
        return snapshot

    # ================================================================= 修改
    def set_status(self, claim_id: str, status: str) -> bool:
        if status not in (STATUS_CANDIDATE, STATUS_CONFIRMED, STATUS_SUPERSEDED, STATUS_FORGOTTEN):
            raise ValueError(f"未知的断言状态: {status}")
        changes = {"status": status, "last_seen": datetime.now().isoformat(timespec="seconds")}
        if status in ("superseded", "forgotten"):
            changes.update(retracted_at=epoch(), invalidated_reason=status)
        return self._manual(claim_id, changes)

    def edit_claim(self, claim_id: str, **fields: Any) -> bool:
        changes = {
            k: int(bool(v)) if k == "pinned" else T.normalize(str(v))
            for k, v in fields.items()
            if k in {"text", "slot_key", "category", "pinned"}
        }
        return bool(changes) and self._manual(claim_id, changes)

    def _manual(self, claim_id, changes):
        with self.db.write():
            old = self.get_claim(claim_id)
            if not old or (
                old.status in ("superseded", "forgotten")
                and changes.get("status") in ("confirmed", "candidate")
            ):
                return False
            if changes.keys() & {"text", "slot_key", "category"}:
                category = changes.get("category", old.category)
                slot = changes.get("slot_key", old.slot_key)
                changes.update(
                    canonical_slot=canonical(slot, category),
                    **infer_temporal_bounds(
                        category, slot, changes.get("text", old.text), anchor_now=epoch()
                    ),
                )
            revise(self.db, "claim", old.id, changes, reason="manual")
            self.db.bump_revision()
            return True

    def vote(self, claim_id: str, *, support: int = 0, dispute: int = 0) -> bool:
        cursor = self.db.execute(
            "UPDATE claims SET support_score = MAX(0, support_score + ?),"
            " dispute_score = MAX(0, dispute_score + ?) WHERE world_id = ? AND claim_id = ?",
            (support, dispute, self.world_id, claim_id),
        )
        self.db.bump_revision()
        return bool(cursor.rowcount)

    def delete_claim(self, claim_id: str) -> bool:
        cursor = self.db.execute(
            "DELETE FROM claims WHERE world_id = ? AND claim_id = ?", (self.world_id, claim_id)
        )
        self.db.execute(
            "DELETE FROM evidence WHERE world_id = ? AND claim_id = ?", (self.world_id, claim_id)
        )
        self.db.bump_revision()
        return bool(cursor.rowcount)

    # ============================================================== 候选画像
    def add_candidate(
        self,
        *,
        category: str,
        text: str,
        slot_key: str = "",
        source: str = "distillation",
        evidence: str = "",
        message_id: int | None = None,
    ) -> int:
        with self.db.write():
            if message_id is not None:
                prior = self.db.scalar(
                    "SELECT item_id FROM memory_sources WHERE world_id=? AND kind='candidate' AND message_id=? AND source_hash=?",
                    (self.world_id, message_id, slot_key),
                )
                if prior:
                    return int(prior)
            key = self._candidate(category, text, slot_key, source, evidence)
            if key and message_id is not None:
                self.db.execute(
                    "INSERT INTO memory_sources(world_id,kind,item_id,message_id,source_hash,quote,source_type) VALUES(?,'candidate',?,?,?,?,?)",
                    (self.world_id, str(key), message_id, slot_key, evidence, source),
                )
            return key

    def _candidate(self, category, text, slot_key, source, evidence):
        cleaned = T.truncate(T.normalize(text), 300)
        if not cleaned:
            return 0
        now = datetime.now().isoformat(timespec="seconds")
        existing = self.db.query_one(
            "SELECT id, reinforcement FROM candidates WHERE world_id = ? AND slot_key = ? AND text = ?",
            (self.world_id, slot_key, cleaned),
        )
        if existing is not None:
            self.db.execute(
                "UPDATE candidates SET reinforcement = reinforcement + 1, last_seen = ? WHERE id = ?",
                (now, existing["id"]),
            )
            return int(existing["id"])

        cursor = self.db.execute(
            "INSERT INTO candidates(world_id, category, slot_key, text, status, reinforcement,"
            " first_seen, last_seen, source, evidence) VALUES(?,?,?,?,'candidate',1,?,?,?,?)",
            (self.world_id, category, slot_key, cleaned, now, now, source, T.truncate(evidence, 400)),
        )
        return int(cursor.lastrowid or 0)

    def candidates(self, *, status: str = "candidate", limit: int = 200) -> list[Candidate]:
        rows = self.db.query(
            "SELECT * FROM candidates WHERE world_id = ? AND status = ?"
            " ORDER BY reinforcement DESC, last_seen DESC LIMIT ?",
            (self.world_id, status, limit),
        )
        return [
            Candidate(
                id=row["id"],
                category=row["category"],
                slot_key=row["slot_key"],
                text=row["text"],
                status=row["status"],
                reinforcement=int(row["reinforcement"]),
                first_seen=row["first_seen"],
                last_seen=row["last_seen"],
                source=row["source"],
                evidence=row["evidence"],
            )
            for row in rows
        ]

    def promote_candidates(self, *, threshold: int = REINFORCE_THRESHOLD, batch_id: str = "") -> int:
        """把反复出现的候选提升为正式断言。返回提升条数。

        **提升 = claim 变成 confirmed**。早先只调 `upsert_claim(evidence_kind="compression")`，
        而 compression 只会生成 candidate（或在已有 candidate 上强化），
        于是「转正」之后 claim 仍是「待确认」，候选行却已经被标成 promoted 不再出现——
        两边都说自己赢了，实际什么都没确认。

        另一条边界：如果这个槽位已经有**用户亲口确认**的说法，候选不该顶掉它。
        那种情况只留下证据、不转正（否则 prompt 里会出现同一槽位的两个冲突结论）。
        """
        promoted = 0
        for candidate in self.candidates(limit=200):
            if candidate.reinforcement < threshold:
                continue

            slot_key = candidate.slot_key or "未分类"
            active = self._active_claim_for_slot(candidate.category, slot_key, "shared")
            if (
                active is not None
                and active.status == STATUS_CONFIRMED
                and not _similar(active.text, candidate.text)
            ):
                log.info(
                    "候选「%s」与已确认的「%s」冲突，保留已确认的那条",
                    candidate.text[:30],
                    active.text[:30],
                )
                continue

            outcome = self.upsert_claim(
                category=candidate.category,
                slot_key=slot_key,
                text=candidate.text,
                evidence_quote=candidate.evidence,
                evidence_kind="compression",
                batch_id=batch_id,
            )
            if not outcome.claim_id or (outcome.claim and outcome.claim.dispute_score):
                continue
            self._manual(
                outcome.claim_id, dict(status=STATUS_CONFIRMED, confirmed_reason="promoted_from_candidates")
            )
            self.db.execute(
                "UPDATE candidates SET status = 'promoted' WHERE id = ?", (candidate.id,)
            )
            promoted += 1
        if promoted:
            self.db.bump_revision()
        return promoted

    # =========================================================== 原样导入
    def import_claim(
        self,
        *,
        claim_id: str,
        category: str,
        slot_key: str,
        text: str,
        status: str = STATUS_CONFIRMED,
        persona_scope: str = "shared",
        support_score: int = 0,
        dispute_score: int = 0,
        first_seen: str = "",
        last_seen: str = "",
        confirmed_reason: str = "",
        superseded_by: str = "",
        pinned: bool = False,
    ) -> bool:
        """按原样写入一条断言（含 history 状态），**不走 supersede 逻辑**。

        专供迁移使用：外部系统（桌宠）里的 claim 可能已是 superseded，导入时必须
        保留它的状态与依赖链，否则历史会被"重演"成新断言。

        **同一个 claimId 再出现时更新而不是忽略**：桌宠那边是会改主意的——
        把「他喜欢喝咖啡」改成「他讨厌咖啡」、或把 confirmed 标成 forgotten。
        早先用 `INSERT OR IGNORE`，这些变化永远同步不过来，报告还会显示 status=ok、
        imported.claims=0，并附一句「重复启动是正常现象」——把 bug 说成了正常。

        返回值：**只有新建**返回 True（调用方拿它统计「新导入几条」）；
        更新会落库并记一条日志，但不算新增。`pinned` 保留 bot 侧的值，不被覆盖。
        """
        if not claim_id or not text.strip():
            return False
        now = datetime.now().isoformat(timespec="seconds")
        existing = self.db.query_one(
            "SELECT claim_id FROM claims WHERE world_id = ? AND claim_id = ?",
            (self.world_id, claim_id),
        )
        cursor = self.db.execute(
            "INSERT INTO claims"
            "(world_id, claim_id, category, slot_key, text, persona_scope, status,"
            " support_score, dispute_score, first_seen, last_seen, confirmed_reason,"
            " superseded_by, pinned) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)"
            " ON CONFLICT(world_id, claim_id) DO UPDATE SET"
            "   category = excluded.category,"
            "   slot_key = excluded.slot_key,"
            "   text = excluded.text,"
            "   persona_scope = excluded.persona_scope,"
            "   status = excluded.status,"
            "   support_score = excluded.support_score,"
            "   dispute_score = excluded.dispute_score,"
            "   last_seen = excluded.last_seen,"
            "   confirmed_reason = excluded.confirmed_reason,"
            "   superseded_by = excluded.superseded_by"
            " WHERE claims.category IS NOT excluded.category"
            "    OR claims.slot_key IS NOT excluded.slot_key"
            "    OR claims.text IS NOT excluded.text"
            "    OR claims.persona_scope IS NOT excluded.persona_scope"
            "    OR claims.status IS NOT excluded.status"
            "    OR claims.support_score IS NOT excluded.support_score"
            "    OR claims.dispute_score IS NOT excluded.dispute_score"
            "    OR claims.superseded_by IS NOT excluded.superseded_by",
            (
                self.world_id,
                claim_id,
                category if category in CATEGORY_LABELS else "stable",
                T.normalize(slot_key) or "未分类",
                T.truncate(T.normalize(text), 400),
                persona_scope,
                status,
                support_score,
                dispute_score,
                first_seen or now,
                last_seen or now,
                confirmed_reason,
                superseded_by,
                1 if pinned else 0,
            ),
        )
        changed = bool(cursor.rowcount)
        if changed:
            self.db.bump_revision()
            if existing is not None:
                log.info("断言已按外部来源更新: %s", claim_id)
        return changed and existing is None

    def import_evidence(self, records: list[dict[str, Any]]) -> int:
        """批量写入证据账本。返回实际写入条数。"""
        written = 0
        for record in records:
            claim_id = str(record.get("claimId") or record.get("claim_id") or "")
            if not claim_id:
                continue
            cursor = self.db.execute(
                "INSERT OR IGNORE INTO evidence"
                "(world_id, evidence_id, claim_id, category, slot_key, value, persona_scope,"
                " evidence_kind, evidence_quote, source_fingerprint, batch_id, occurred_at)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    self.world_id,
                    str(record.get("evidenceId") or record.get("evidence_id") or T.new_id("ev")),
                    claim_id,
                    str(record.get("category") or ""),
                    str(record.get("slotKey") or record.get("slot_key") or ""),
                    T.truncate(str(record.get("value") or ""), 400),
                    str(record.get("personaScope") or "shared"),
                    str(record.get("evidenceKind") or "explicit"),
                    T.truncate(str(record.get("evidenceQuote") or ""), 400),
                    # 桌宠线上存档用的是 *Utc 后缀（occurredAtUtc / sourceMessageFingerprint），
                    # 早期逆向时按短名写过一版。两个都认：认错了只会让证据落在"导入那一刻"，
                    # 时间线一错，`evidence_for` 按时间倒序给的就不再是最近的那条证据。
                    str(record.get("sourceFingerprint") or record.get("sourceMessageFingerprint") or ""),
                    str(record.get("batchId") or "import"),
                    str(
                        record.get("occurredAt")
                        or record.get("occurredAtUtc")
                        or datetime.now().isoformat(timespec="seconds")
                    ),
                ),
            )
            written += cursor.rowcount or 0
        if written:
            self.db.bump_revision()
        return written

    def import_candidate(
        self,
        *,
        category: str,
        text: str,
        slot_key: str = "",
        status: str = "candidate",
        reinforcement: int = 1,
        first_seen: str = "",
        last_seen: str = "",
        source: str = "import",
        evidence: str = "",
    ) -> bool:
        if not text.strip():
            return False
        now = datetime.now().isoformat(timespec="seconds")
        cursor = self.db.execute(
            "INSERT OR IGNORE INTO candidates"
            "(world_id, category, slot_key, text, status, reinforcement, first_seen, last_seen,"
            " source, evidence) VALUES(?,?,?,?,?,?,?,?,?,?)",
            (
                self.world_id,
                category,
                slot_key,
                T.truncate(T.normalize(text), 300),
                status,
                max(1, reinforcement),
                first_seen or now,
                last_seen or now,
                source,
                T.truncate(evidence, 400),
            ),
        )
        return bool(cursor.rowcount)

    # ================================================================ prompt
    def render_for_prompt(self, *, per_category: int = 8, include_candidates: bool = True) -> str:
        """拼成给模型看的画像摘要。刻意短——它是常驻上下文。"""
        from app.memory.cognition import overrides
        hidden = overrides(self)
        snapshot = self.snapshot(include_candidates=include_candidates)
        blocks: list[str] = []

        for category in CATEGORY_ORDER:
            claims = [c for c in getattr(snapshot, category, []) if f"claim:{c.id}" not in hidden]
            if not claims:
                continue
            # 先固定，再按支持度
            ordered = sorted(claims, key=lambda c: (not c.pinned, -c.support_score, c.slot_key))
            lines = [
                f"- {claim.slot_key}：{claim.text}"
                + ("" if claim.status == STATUS_CONFIRMED else "（待确认）")
                for claim in ordered[:per_category]
            ]
            blocks.append(f"【{CATEGORY_LABELS[category]}】\n" + "\n".join(lines))

        return "\n".join(blocks)

    def counts(self) -> dict[str, Any]:
        by_status = {
            row["status"]: int(row["n"])
            for row in self.db.query(
                "SELECT status, COUNT(*) AS n FROM claims WHERE world_id = ? GROUP BY status",
                (self.world_id,),
            )
        }
        by_category = {
            row["category"]: int(row["n"])
            for row in self.db.query(
                "SELECT category, COUNT(*) AS n FROM claims"
                " WHERE world_id = ? AND status IN ('confirmed','candidate') GROUP BY category",
                (self.world_id,),
            )
        }
        return {
            "byStatus": by_status,
            "byCategory": by_category,
            "candidates": len(self.candidates()),
            "evidence": int(
                self.db.scalar(
                    "SELECT COUNT(*) FROM evidence WHERE world_id = ?", (self.world_id,), default=0
                )
            ),
        }

    @staticmethod
    def _row_to_claim(row: sqlite3.Row) -> Claim:
        return Claim(
            id=row["id"],
            claim_id=row["claim_id"],
            category=row["category"],
            slot_key=row["slot_key"],
            text=row["text"],
            persona_scope=row["persona_scope"],
            status=row["status"],
            support_score=int(row["support_score"]),
            dispute_score=int(row["dispute_score"]),
            first_seen=row["first_seen"],
            last_seen=row["last_seen"],
            confirmed_reason=row["confirmed_reason"],
            superseded_by=row["superseded_by"],
            pinned=bool(row["pinned"]),
            **{
                k: row[k]
                for k in (
                    "canonical_slot",
                    "context_key",
                    "temporal_scope",
                    "valid_from",
                    "valid_until",
                    "event_at",
                    "expires_at",
                    "recorded_at",
                    "retracted_at",
                    "revision",
                    "invalidated_reason",
                    "subject_key",
                )
            },
        )


_ = json  # 保留：将来 evidence 里可能塞结构化 payload
