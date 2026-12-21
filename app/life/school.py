"""School term overrides. Public holidays still supply their names and anniversaries."""

import json
from datetime import date, timedelta
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.life.china_calendar import lunar_dates


class Term(BaseModel):
    model_config = ConfigDict(extra="forbid")
    year: int = Field(ge=2000, le=2199)
    revision: int = Field(default=0, ge=0)
    winter: tuple[date, date] | None = None
    summer: tuple[date, date] | None = None
    exceptions: dict[date, Literal["返校", "考试", "休息"]] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_days(self):
        for span in (self.winter, self.summer):
            if span and (span[0] > span[1] or any(d.year != self.year for d in span)):
                raise ValueError("假期起止应在所选年份内且按时间排列")
        if self.winter and self.summer and self.winter[1] >= self.summer[0]:
            raise ValueError("寒暑假日期重叠或顺序不正确")
        if any(day.year != self.year for day in self.exceptions):
            raise ValueError("例外日期应在所选年份内")
        return self


def term(db, year):
    raw = db.get_meta(f"school:{year}")
    if raw:
        return Term.model_validate_json(raw)
    md = lunar_dates().get(str(year), {}).get("春节（正月初一）")
    festival = date.fromisoformat(f"{year}-{md}") if md else None
    return Term(
        year=year,
        summer=(date(year, 7, 1), date(year, 8, 31)),
        winter=(festival - timedelta(days=14), festival + timedelta(days=14)) if festival else None,
    )


def save(db, value, now, world="default"):
    with db.write():
        if term(db, value.year).revision != value.revision:
            raise ValueError("校历已更新，请刷新")
        current = value.model_copy(update={"revision": value.revision + 1})
        db.set_meta(f"school:{value.year}", current.model_dump_json())
        # Regenerate unedited future drafts lazily. Never rewrite the past or today's active slot.
        rows = db.query(
            "SELECT date,plan_json FROM life_day_plans WHERE world_id='default' AND date>? AND date LIKE ?",
            (now.date().isoformat(), f"{value.year}-%"),
        )
        for row in rows:
            plan = json.loads(row["plan_json"])
            if not plan.get("edited_at") and plan.get("conditions", {}).get("school", "") != label(
                db, date.fromisoformat(row["date"])
            ):
                db.set_meta(f"school:previous:{row['date']}:{current.revision}", row["plan_json"])
                db.execute("DELETE FROM life_day_plans WHERE world_id='default' AND date=?", (row["date"],))
        from app.life.journey import recheck

        recheck(db, now, world)
        db.bump_revision()
        return current


def label(db, day):
    calendar = term(db, day.year)
    if day in calendar.exceptions:
        return calendar.exceptions[day]
    for span, name in ((calendar.winter, "寒假"), (calendar.summer, "暑假")):
        if span and span[0] <= day <= span[1]:
            return name
    return ""
