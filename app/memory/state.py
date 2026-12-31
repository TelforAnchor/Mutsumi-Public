"""角色状态：心情、正在做的事、对用户的态度、关系阶段。

这一层是「立体感」的来源——照搬桌宠的状态栏五字段。它每一轮都会被注入
prompt，也可以在后台 GUI 里直接改，改完立刻生效。
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field, replace
from datetime import datetime
from typing import Any

from app.core.logging import get_logger
from app.memory.db import Database
from app.memory.store import DEFAULT_WORLD

log = get_logger("memory.state")

# 情绪轴：-100 到 +100。零点附近是"平静"。
MOOD_MIN = -100.0
MOOD_MAX = 100.0
BASELINE_MIN = -5.0
BASELINE_MAX = 10.0

# 关系阶段按分数推进（分数由长期互动累积，不是每轮硬算）
RELATIONSHIP_STAGES: tuple[tuple[float, str], ...] = (
    (0.0, "刚认识"),
    (10.0, "音乐同好"),
    (30.0, "会主动开口的人"),
    (60.0, "很重要的人"),
    (100.0, "心里唯一的那个位置"),
)


def stage_for(score: float) -> str:
    name = RELATIONSHIP_STAGES[0][1]
    for threshold, label in RELATIONSHIP_STAGES:
        if score >= threshold:
            name = label
    return name


def mood_label(mood: float) -> str:
    """把数值翻译成她自己的说法，供 prompt 使用。"""
    if mood <= -60:
        return "很低落"
    if mood <= -25:
        return "有点沉"
    if mood < 15:
        return "安稳"
    if mood < 45:
        return "不错"
    if mood < 75:
        return "心情很好"
    return "少见的轻快"


@dataclass
class CharacterState:
    mood: float = 0.0
    mood_baseline: float = 0.0
    activity: str = ""
    activity_updated: str = ""
    attitude: str = "在意"
    keywords: str = ""
    recent_note: str = ""
    relationship_stage: str = "刚认识"
    relationship_score: float = 0.0
    sleep_state: str = ""
    updated_at: str = ""
    # ---- 生活与情绪惯性 ----
    sub_mood: str = ""
    tension_level: int = 25
    intensity: int = 60
    remaining_turns: int = 0
    half_life_minutes: int = 180
    mood_reason: str = ""
    mood_updated_at: str = ""
    location: str = ""
    is_free: bool = True
    reply_delay_mult: float = 1.0
    slot_key: str = ""

    def mood_text(self) -> str:
        return f"{mood_label(self.mood)}（{self.mood:+.0f}）"

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["moodLabel"] = mood_label(self.mood)
        return data


@dataclass
class StateFields:
    """后台 GUI 可写的字段白名单。"""

    editable: tuple[str, ...] = field(
        default=(
            "mood",
            "mood_baseline",
            "activity",
            "attitude",
            "keywords",
            "recent_note",
            "relationship_stage",
            "relationship_score",
            "sleep_state",
            "location",
            "sub_mood",
            "tension_level",
            "intensity",
            "remaining_turns",
            "half_life_minutes",
            "mood_reason",
            "mood_updated_at",
            "reply_delay_mult",
        )
    )


def feeling_fields(settings, now, label, intensity, reason="", *, turns=3):
    """Snapshot the configured decay when a new feeling starts."""
    half = int(getattr(settings, "emotion_half_life_minutes", 180))
    return dict(sub_mood=label[:16], intensity=intensity, remaining_turns=turns,
                half_life_minutes=max(30, min(1440, half)), mood_reason=reason,
                mood_updated_at=now.isoformat())


class StateStore:
    def __init__(self, db: Database, world_id: str = DEFAULT_WORLD) -> None:
        self.db = db
        self.world_id = world_id

    # ------------------------------------------------------------------- 读
    def get(self) -> CharacterState:
        row = self.db.query_one("SELECT * FROM state WHERE world_id = ?", (self.world_id,))
        if row is None:
            state = CharacterState(updated_at=datetime.now().isoformat(timespec="seconds"))
            self._insert(state)
            return state
        baseline = float(row["mood_baseline"])
        if not BASELINE_MIN <= baseline <= BASELINE_MAX:
            row = self._normalize_legacy_baseline()
        return CharacterState(
            mood=float(row["mood"]),
            mood_baseline=float(row["mood_baseline"]),
            activity=row["activity"],
            activity_updated=row["activity_updated"],
            attitude=row["attitude"],
            keywords=row["keywords"],
            recent_note=row["recent_note"],
            relationship_stage=row["relationship_stage"],
            relationship_score=float(row["relationship_score"]),
            sleep_state=row["sleep_state"],
            updated_at=row["updated_at"],
            sub_mood=row["sub_mood"],
            tension_level=round(row["tension_level"]),
            intensity=round(row["intensity"]),
            remaining_turns=int(row["remaining_turns"]),
            half_life_minutes=int(row["half_life_minutes"]),
            mood_reason=row["mood_reason"],
            mood_updated_at=row["mood_updated_at"],
            location=row["location"],
            is_free=bool(row["is_free"]),
            reply_delay_mult=float(row["reply_delay_mult"]),
            slot_key=row["slot_key"],
        )

    def _normalize_legacy_baseline(self):
        with self.db.write():
            row = self.db.query_one("SELECT * FROM state WHERE world_id = ?", (self.world_id,))
            baseline = float(row["mood_baseline"])
            if BASELINE_MIN <= baseline <= BASELINE_MAX:
                return row
            resting = max(BASELINE_MIN, min(BASELINE_MAX, baseline))
            mood = float(row["mood"])
            # 靠在旧基线上的静息值跟着新基线平移，保留两者原有的小幅差值。
            # 明确的情绪余温或明显偏离基线的瞬时值交给原有半衰期。
            if row["remaining_turns"] == 0 and abs(mood - baseline) <= 5:
                mood = resting + (mood - baseline)
            self.db.execute("UPDATE state SET mood_baseline = ?, mood = ? WHERE world_id = ?",
                            (resting, mood, self.world_id))
            self.db.bump_revision()
            return self.db.query_one("SELECT * FROM state WHERE world_id = ?", (self.world_id,))

    # ------------------------------------------------------------------- 写
    def _insert(self, state: CharacterState) -> None:
        self.db.execute(
            "INSERT OR IGNORE INTO state"
            "(world_id, mood, mood_baseline, activity, activity_updated, attitude, keywords,"
            " recent_note, relationship_stage, relationship_score, sleep_state, updated_at,"
            " sub_mood, tension_level, intensity, remaining_turns, half_life_minutes,"
            " mood_reason, mood_updated_at, location, is_free, reply_delay_mult, slot_key)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                self.world_id,
                state.mood,
                state.mood_baseline,
                state.activity,
                state.activity_updated,
                state.attitude,
                state.keywords,
                state.recent_note,
                state.relationship_stage,
                state.relationship_score,
                state.sleep_state,
                state.updated_at,
                state.sub_mood,
                state.tension_level,
                state.intensity,
                state.remaining_turns,
                state.half_life_minutes,
                state.mood_reason,
                state.mood_updated_at,
                state.location,
                1 if state.is_free else 0,
                state.reply_delay_mult,
                state.slot_key,
            ),
        )

    def patch(self, **fields: Any) -> CharacterState:
        """局部更新。只接受白名单字段，数值会被夹到合法区间。"""
        current = self.get()
        updates: dict[str, Any] = {}

        for key in StateFields().editable:
            if key not in fields:
                continue
            value = fields[key]
            if key == "mood_baseline":
                updates[key] = max(BASELINE_MIN, min(BASELINE_MAX, float(value)))
            elif key in ("mood", "relationship_score"):
                updates[key] = max(MOOD_MIN, min(MOOD_MAX, float(value)))
            elif key in ("tension_level", "intensity"):
                updates[key] = max(0, min(100, int(value)))
            elif key == "remaining_turns":
                updates[key] = max(0, min(20, int(value)))
            elif key == "half_life_minutes":
                updates[key] = max(10, min(1440, int(value)))
            elif key == "reply_delay_mult":
                updates[key] = max(0.5, min(5.0, float(value)))
            else:
                updates[key] = str(value)

        if "relationship_score" in updates and "relationship_stage" not in updates:
            updates["relationship_stage"] = stage_for(float(updates["relationship_score"]))

        if not updates:
            return current

        updates["updated_at"] = datetime.now().isoformat(timespec="seconds")
        if "sub_mood" in updates and updates.get("remaining_turns") and updates.get("mood_updated_at"):
            self.db.set_meta(f"feeling-start:{self.world_id}", updates["mood_updated_at"])
        assignments = ", ".join(f"{key} = ?" for key in updates)
        self.db.execute(
            f"UPDATE state SET {assignments} WHERE world_id = ?",
            [*updates.values(), self.world_id],
        )
        self.db.bump_revision()
        return self.get()

    # --------------------------------------------------------------- 情绪演化
    def apply_mood_drift(self, *, hours: float = 1.0, rate: float = 0.15) -> CharacterState:
        """情绪随时间回归基线。rate 是每小时回归的比例。"""
        state = self.get()
        if hours <= 0:
            return state
        factor = min(1.0, max(0.0, rate * hours))
        new_mood = state.mood + (state.mood_baseline - state.mood) * factor
        if abs(new_mood - state.mood) < 0.5:
            return state
        return self.patch(mood=new_mood)

    def nudge_mood(self, delta: float) -> CharacterState:
        state = self.get()
        return self.patch(mood=state.mood + delta)

    def add_affection(self, delta: float) -> CharacterState:
        state = self.get()
        return self.patch(relationship_score=state.relationship_score + delta,
                          relationship_stage=state.relationship_stage)

    def set_activity(self, activity: str) -> CharacterState:
        iso = datetime.now().isoformat(timespec="seconds")
        state = self.patch(activity=activity)
        self.db.execute(
            "UPDATE state SET activity_updated = ? WHERE world_id = ?", (iso, self.world_id)
        )
        state.activity_updated = iso
        return state

    # ----------------------------------------------------------- 生活与情绪
    def sync_schedule(self, slot: Any, *, slot_key: str, now: datetime | None = None) -> CharacterState:
        """把作息时段同步进状态。

        只有**时段变了**才覆盖 activity/location：
        用户在本时段内手动改过 activity，不会被下一次心跳冲掉。
        """
        state = self.get()
        if state.slot_key == slot_key and state.activity:
            return state
        moment = (now or datetime.now()).isoformat(timespec="seconds")
        self.db.execute(
            "UPDATE state SET activity = ?, activity_updated = ?, location = ?, is_free = ?,"
            " reply_delay_mult = ?, slot_key = ?, updated_at = ? WHERE world_id = ?",
            (
                str(getattr(slot, "activity", "")),
                moment,
                str(getattr(slot, "location", "")),
                1 if getattr(slot, "is_free", True) else 0,
                float(getattr(slot, "reply_delay_mult", 1.0) or 1.0),
                slot_key,
                moment,
                self.world_id,
            ),
        )
        self.db.bump_revision()
        return self.get()

    def projected(self, state, moment):
        """Read-only decay. Keep fractional values until the boundary of the public snapshot."""
        try:
            last = datetime.fromisoformat(state.mood_updated_at)
        except (TypeError, ValueError):
            return state
        if last.tzinfo is None:
            last = last.replace(tzinfo=moment.tzinfo)
        elif moment.tzinfo is None:
            moment = moment.replace(tzinfo=last.tzinfo)
        minutes = (moment - last).total_seconds() / 60
        if minutes < 1:
            return state
        half = max(1, state.half_life_minutes)
        weight = 0.5 ** (minutes / half)
        # Rounding a small change at every heartbeat used to prevent recovery altogether.
        raw = self.db.query_one("SELECT intensity,tension_level FROM state WHERE world_id=?", (self.world_id,))
        result = replace(state, mood=state.mood_baseline + (state.mood - state.mood_baseline) * weight,
                         intensity=40 + (raw["intensity"] - 40) * weight,
                         tension_level=25 + (raw["tension_level"] - 25) * weight,
                         mood_updated_at=moment.isoformat(timespec="seconds"))
        if state.remaining_turns > 0:
            anchor = self.db.get_meta(f"feeling-start:{self.world_id}")
            start = datetime.fromisoformat(anchor) if anchor else last
            if start.tzinfo is None:
                start = start.replace(tzinfo=moment.tzinfo)
            if (moment - start).total_seconds() >= half * 120:
                result = replace(result, remaining_turns=0, sub_mood="", mood_reason="")
        return result

    def at(self, now):
        state = self.projected(self.get(), now)
        return replace(state, intensity=round(state.intensity), tension_level=round(state.tension_level))

    def decay_emotion(self, *, now: datetime | None = None) -> CharacterState:
        moment = now or datetime.now()
        with self.db.write():
            current = self.get()
            if not current.mood_updated_at:
                self.db.execute("UPDATE state SET mood_updated_at=? WHERE world_id=?",
                                (moment.isoformat(timespec="seconds"), self.world_id))
                return self.get()
            state = self.projected(current, moment)
            if state is current:
                return current
            key = f"feeling-start:{self.world_id}"
            if current.remaining_turns and not self.db.get_meta(key):
                self.db.set_meta(key, current.mood_updated_at)
            self.db.execute(
                "UPDATE state SET mood=?, intensity=?, tension_level=?, mood_updated_at=?,"
                " remaining_turns=?, sub_mood=?, mood_reason=?, updated_at=? WHERE world_id=?",
                (state.mood, state.intensity, state.tension_level, state.mood_updated_at,
                 state.remaining_turns, state.sub_mood, state.mood_reason, state.mood_updated_at, self.world_id))
            self.db.bump_revision()
            return self.get()

    def consume_turn(self) -> CharacterState:
        """每条消息消耗一轮情绪余温；归零后撤掉临时情绪标签。"""
        state = self.get()
        if state.remaining_turns <= 0:
            return state
        left = state.remaining_turns - 1
        if left <= 0:
            self.db.execute(
                "UPDATE state SET remaining_turns = 0, sub_mood = '', mood_reason = ''"
                " WHERE world_id = ?",
                (self.world_id,),
            )
        else:
            self.db.execute(
                "UPDATE state SET remaining_turns = ? WHERE world_id = ?", (left, self.world_id)
            )
        return self.get()

    # --------------------------------------------------------------- prompt
    def status_line(self, *, activity_age_minutes: float | None = None, state: CharacterState | None = None,
                    include_profile: bool = True) -> str:
        """拼成给模型看的「状态栏」——照搬桌宠的格式。"""
        state = state or self.get()
        parts = [
            f"心情：{mood_label(state.mood)}",
            f"正在做：{state.activity or '发呆'}",
        ]
        if state.remaining_turns and state.sub_mood:
            parts.append(f"心里还留着一点{state.sub_mood}" if state.intensity < 55 else f"此刻{state.sub_mood}")
        if state.location:
            parts.append(f"在：{state.location}")
        if include_profile:
            parts.append(f"对{_user_word()}：{state.attitude or '在意'}")
        if include_profile and state.keywords:
            parts.append(f"关键词：{state.keywords}")
        if include_profile and state.recent_note:
            parts.append(f"近况：{state.recent_note}")
        if activity_age_minutes is not None and activity_age_minutes > 150:
            parts.append("（这件事已经做了挺久了）")
        return "；".join(parts)


def _user_word() -> str:
    return "他"


_ = MOOD_MAX  # 明确保留，供后台滑杆使用
