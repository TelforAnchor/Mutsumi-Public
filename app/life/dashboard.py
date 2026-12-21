"""Shared director view for the console and paired clients."""

from __future__ import annotations

import json
from math import ceil

from app.companion import learning
from app.life.director import carryover_threads, history
from app.life.episodes import ongoing
from app.life.timeline import phase_rows


def director_view(stack, role, *, weather=None, moments=None):
    now, plan = role.now, role.plan or {}
    settings = stack.settings
    recent, counts = history(stack, now)
    cached_seed = json.loads(stack.db.get_meta("life:seasonal_seed:tokyo") or "{}")
    reading = learning.reading_activity(stack, now)[1]
    decision = json.loads(stack.db.get_meta(f"autonomy:{stack.world_id}") or "{}")
    weather = weather.cached() if weather and settings.weather_enabled else None
    seeds = plan.get("seasonal_seeds") or {
        "weather": weather.summary_line() if weather else "",
        "seasonal": cached_seed.get("seed") or {} if (
            settings.life_seasonal_search_enabled and cached_seed.get("expires", 0) > now.timestamp()
        ) else {},
    }
    if (getattr(role, "phase", None) or {}).get("journey"):
        seeds = {}
    return {
        "date": now.date().isoformat(),
        "timeline": phase_rows(stack.db, plan, now, stack.world_id),
        "daily_episodes": ongoing(stack, now),
        "director_enabled": settings.life_schedule_enabled and settings.life_schedule_templates_enabled,
        "director_status": "manual" if plan.get("edited_at") else plan.get("director_status", ""),
        "day_theme": plan.get("day_theme") or "",
        "seasonal_seeds": seeds,
        "carryover_threads": carryover_threads(recent),
        "repeated_categories": {category: count for category, count in counts.items() if count >= 2},
        "last_autonomy": {key: decision[key] for key in ("action", "at", "reason", "status", "execution_reason")
                          if key in decision} if decision.get("at") else None,
        "cooldowns": {
            "reading_minutes": ceil(learning.cooldown_seconds(stack, now, reading) / 60),
            "moments_minutes": moments.cooldown_minutes(now) if moments else None,
        },
    }
