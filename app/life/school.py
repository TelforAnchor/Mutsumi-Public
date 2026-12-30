"""School term overrides. Public holidays still supply their names and anniversaries."""

import json
import re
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
    announced: dict[Literal["winter", "summer"], date] = Field(default_factory=dict)
    exceptions: dict[date, Literal["返校", "考试", "休息"]] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_days(self):
        for span in (self.winter, self.summer):
            if span and (span[0] > span[1] or any(d.year != self.year for d in span)):
                raise ValueError("假期起止应在所选年份内且按时间排列")
        for key, day in self.announced.items():
            span = getattr(self, key)
            if not span or day > span[1]:
                raise ValueError("通知日期需要对应假期且不能晚于假期结束")
        if self.winter and self.summer and self.winter[1] >= self.summer[0]:
            raise ValueError("寒暑假日期重叠或顺序不正确")
        if any(day.year != self.year for day in self.exceptions):
            raise ValueError("例外日期应在所选年份内")
        return self


def term(db, year):
    raw = db.get_meta(f"school:{year}")
    if raw:
        return Term.model_validate_json(raw)
    return default_term(year)


def default_term(year):
    md = lunar_dates().get(str(year), {}).get("春节（正月初一）")
    festival = date.fromisoformat(f"{year}-{md}") if md else None
    return Term(
        year=year,
        summer=(date(year, 7, 1), date(year, 8, 31)),
        winter=(festival - timedelta(days=15), festival + timedelta(days=15)) if festival else None,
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


PERIODS = {"winter": "寒假", "summer": "暑假"}
GUIDANCE = "。日期照录到日，估算说大约。假期结束日不等于开学日，未收到通知不能编老师原话，假期也要核对其他安排。"
_MONTH_DAY = re.compile(r"(\d{1,2}|[一二三四五六七八九十]{1,2})月(\d{1,2}|[一二三四五六七八九十]{1,3})[号日]")


def knowledge(db, today, *, year=None, focus="", day=None):
    """Read dates directly. Never generate a future plan to answer a calendar question."""
    year = day.year if day else year
    if not 2000 <= (year if year is not None else today.year) <= 2199:
        raise ValueError("校历支持 2000 至 2199 年")
    result = []
    for y in ([year] if year else [today.year, today.year + 1]):
        if y > 2199:
            break
        saved = term(db, y)
        for key, name in PERIODS.items():
            if focus in PERIODS.values() and focus != name:
                continue
            notice = saved.announced.get(key)
            hidden = notice and notice > today
            known = default_term(y) if hidden else saved
            span = getattr(known, key)
            if not span:
                if year or focus == name and y == today.year:
                    result.append(f"{y}年{name}未定")
                continue
            start, end = span
            if not year and end < today:
                continue
            if day and not start <= day <= end:
                continue
            source = (f"学校已于{notice}通知" if notice and not hidden else
                      "按校历暂排，未见通知" if known.revision else "按春节前后各15天估算" if key == "winter"
                      else "按七八月估算")
            line = f"{name} {start} 至 {end}（{source}）"
            changes = [f"{d}{kind}" for d, kind in sorted(saved.exceptions.items()) if start <= d <= end]
            if changes:
                line += "，例外优先：" + "、".join(changes[:6]) + ("等，需按日核对" if len(changes) > 6 else "")
            result.append(line)
            if not year:
                break
        if day:
            # Exact date overrides are real constraints, even outside the breaks.
            rule = saved.exceptions.get(day)
            covered = any(" 至 " in line for line in result)
            result.insert(0, f"{day}：" + (rule or ("按下列校历" if covered else "未查到假期或例外，不能据此断言有课或有空")))
        if result and not year:
            break
    return "；".join(result or ["暂无可确认的假期"])


def for_turn(db, today, text, previous=""):
    """Give both stages the same small calendar excerpt for direct and follow-up questions."""
    cue = r"寒暑?假|暑假|放假|开学|返校|校历|学期结束|学校.{0,6}假期"
    if _MONTH_DAY.search(text) and re.search(r"上课|有课|考试|能.{0,5}出去|一起.{0,5}去", text):
        cue += r"|上课|有课|考试|出去|一起"
    if not re.search(cue, text):
        if not (re.search(cue, previous) and (_MONTH_DAY.search(text) or re.search(
                r"几号|哪天|多久|什么时候|到几月|放几天|通知|确定|能去|能出去|能一起|考试|几月|[明去今]年呢", text))):
            return ""
        text = previous + "\n" + text
    if re.search(r"我(?:们公司|们单位|们学校|的公司|的单位|的学校|公司|单位).{0,8}(?:放假|开学)", text) and not re.search(r"你|睦", text):
        return ""
    years = re.findall(r"(?<!\d)(20\d\d|21\d\d)年|((?:去|今|明|后)年)", text)
    year = None
    if years:
        number, relative = years[-1]
        year = int(number) if number else today.year + {"去年": -1, "今年": 0, "明年": 1, "后年": 2}[relative]
    names = re.findall("寒假|暑假", text.replace("寒暑假", "寒假暑假"))
    focus = names[-1] if names and len(set(names)) == 1 else ""
    if year is not None and not 2000 <= year <= 2199:
        return "没有相应年份的校历。"
    if set(names) == set(PERIODS.values()) and year is None:
        return "；".join(knowledge(db, today, focus=k) for k in PERIODS.values())
    dates = _MONTH_DAY.findall(text)
    if dates:
        from app.core.time_awareness import number
        m, d = map(number, dates[-1])
        try:
            day = date(year or today.year + int((m, d) < (today.month, today.day)), m, d)
        except ValueError:
            return "日期无效，需确认。"
        return knowledge(db, today, day=day) if day.year <= 2199 else "没有相应年份的校历。"
    return knowledge(db, today, year=year, focus=focus)
