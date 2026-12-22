"""日程开始与结束各记一次，作为角色的经历素材，不直接发送消息。"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta
from typing import Any


def sync(stack: Any, plan: dict[str, Any] | None, now: datetime, *, resolved=False, settings=None) -> int:
    if not plan:
        return 0
    db = stack.db
    day = datetime.fromisoformat(plan["date"])
    from app.life.templates import result_applicable
    from app.life.time import local_time
    from app.life.timeline import effective_day

    settings = settings or getattr(stack, "settings", None)
    autonomous_outcomes = getattr(settings, "life_autonomous_outcomes", True)
    zone = str(getattr(settings, "timezone", "Asia/Shanghai"))
    now = local_time(now, zone)
    phases = (plan if resolved else effective_day(db, plan, zone, autonomous=getattr(settings, "companion_enabled", True)))["phases"]
    count = 0
    for index, phase in enumerate(phases):
        if phase.get("journey"):
            # The itinerary already records each revision privately. Never publish a location
            # or fabricate an experience at a clock boundary.
            continue
        original_candidate = phase
        if not phase.get("autonomous") and not result_applicable(phase):
            phase = {**phase, "result_text": "这一阶段告一段落，旧候选与活动不相符，具体进展未确认", "mood_label": "", "mood_text": ""}
        if autonomous_outcomes:
            phase = {**phase, "experience": "", "result_text": "具体经历未记录",
                     "mood_label": "", "mood_text": ""}
        def boundary(value: str) -> datetime:
            hour, minute = map(int, value.split(":"))
            return day + timedelta(hours=hour, minutes=minute)

        start, end = boundary(phase["start"]), boundary(phase["end"])
        if end <= start:
            end += timedelta(days=1)
        identity = f"schedule:{plan['date']}:{plan['template_id']}:{phase.get('phase_id') or index}"
        # 今日计划重建不能重写已经发生的经历；改结果只影响尚未结束的阶段。
        for stage, at in (("started", start), ("ended", end), ("feeling", end)):
            if at > now:
                continue
            if stage == "feeling" and (not phase.get("mood_label") or phase.get("interrupted")):
                continue
            key = identity + ":" + stage
            if db.query_one("SELECT id FROM life_events WHERE event_key=?", (key,)):
                continue
            note = (f"开始{phase['event']}" if stage == "started" else
                    f"{phase['event']}结束后的感受：{phase.get('mood_label', '')}，{phase.get('mood_text', '')}" if stage == "feeling" else
                    f"{phase['event']}结束：{phase.get('experience') or ''}{phase.get('result_text', '')}")
            details = {"source": "role_schedule_simulation", "stage": stage,
                       "phase": {k: v for k, v in phase.items() if k not in {"director_detail", "episode_update", "photo_cue", "micro_hook"}},
                       "original_candidate": original_candidate if original_candidate != phase
                       and not original_candidate.get("director_detail") else None,
                       "schedule_date": plan["date"], "revision": hashlib.sha256(json.dumps(phase, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:16]}
            recent = 0 <= (now - at).total_seconds() <= 3600
            with db.write():
                cursor = db.execute("INSERT OR IGNORE INTO life_events(thread_id,at,kind,note,shareable,shared,created_at,event_key,details_json)"
                                    " VALUES(NULL,?,?,?,?,0,?,?,?)",
                                    (at.isoformat(), f"schedule_{stage}", note[:300], int(recent and not autonomous_outcomes), now.isoformat(), key,
                                     json.dumps(details, ensure_ascii=False)))
                if not cursor.rowcount:
                    continue
                count += 1
                if stage == "ended":
                    from app.companion.learning import finish
                    from app.life.director import realize
                    from app.life.facts import aware

                    count += realize(stack, identity, phase, aware(at, zone), aware(now, zone))
                    finish(db, identity, phase, at, recent)
                if stage == "feeling" and recent:
                    # 只改变已完成活动带来的余温；不覆盖关系或给未回复附加负面含义。
                    for state in {item.state.world_id: item.state for item in stack.all_world_stacks()}.values():
                        current = state.get()
                        if current.remaining_turns and current.intensity >= 35:
                            continue
                        state.patch(sub_mood=phase.get("mood_label") or "平静", intensity=20,
                                    remaining_turns=3, half_life_minutes=45, mood_reason=note[:200],
                                    mood_updated_at=now.isoformat())
    return count
