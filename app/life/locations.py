"""日程地点与同一物理范围的判定。"""
from __future__ import annotations

import re

_BROAD = {"自己家中", "公寓", "家中", "家里", "月之森", "月之森校园", "学校", "校园", "路上", "通勤路上"}
_CAMPUS = {"琴房外", "教室", "食堂", "图书馆", "天台", "花坛", "琴房", "走廊", "校园", "校门口", "园艺部", "小卖部"}
_ROOMS = {"玄关", "沙发旁", "沙发边", "窗边", "餐桌旁", "门廊", "公寓门口", "客厅沙发旁", "卧室", "客厅", "厨房", "阳台", "家门口", "自己的房间", "餐桌边", "家中琴房"}

def area(place: str) -> str:
    if re.search(r"酒店|旅馆|民宿", place):
        return place.split("窗边")[0].split("沙发")[0]
    if re.search(r"路上|通勤|通学路|公交|车上|车站", place):
        return "transit"
    if place.startswith(("公园", "便利店")):
        return "公园" if place.startswith("公园") else "便利店"
    if place in _CAMPUS:
        return "school"
    if re.search(r"月之森|学校|校园|教室|食堂", place) and "舞蹈教室" not in place:
        return "school"
    if re.search(r"玄关|门廊|沙发|窗边|公寓|家中|家里|家门口|卧室|客厅|餐桌|餐厅|厨房|阳台|自己的房间", place):
        return "home"
    return place


def same_place(first: str, second: str) -> bool:
    """兼容大地点和同一地点的细化，区分两个明确的房间。"""
    if not first or not second or area(first) != area(second):
        return False
    return (first in _BROAD or second in _BROAD or first in second or second in first
            or {first, second} <= {"卧室", "自己的房间"})


def refine_place(current: str, proposed: str) -> str:
    """模型只能在已知范围内使用有定义的子地点。"""
    if current == proposed:
        return current
    scope = area(current)
    if scope == "school" and proposed == "窗边":
        return current.removesuffix("窗边") + "窗边"
    if scope == "home" and proposed == "走廊":
        return "公寓走廊"
    if scope == "school" and proposed.removeprefix("月之森") in _CAMPUS:
        proposed = "月之森" + proposed.removeprefix("月之森")
    if scope == "home" and proposed in _ROOMS and proposed not in {"卧室", "厨房", "客厅", "阳台"}:
        return proposed
    if proposed in {"公园长椅", "便利店门口"} and scope == area(proposed):
        return proposed
    if not same_place(current, proposed):
        return ""
    if proposed in _BROAD:
        return current
    if proposed in _ROOMS or proposed.removeprefix("月之森") in _CAMPUS:
        return proposed
    return ""


_SCHOOL = {
    "morning": "家中", "commute": "通学路上", "first": "月之森教室", "late_morning": "月之森教室",
    "lunch": "月之森", "afternoon": "月之森教室", "after_school": "回家路上", "evening": "家中",
    "night": "自己的房间", "sleep": "卧室",
}
_ITINERARIES = {
    "school_free": _SCHOOL, "school_busy": _SCHOOL, "rainy_school": _SCHOOL,
    "irregular": {**_SCHOOL, "am": "月之森教室", "pm": "月之森教室"},
    "group_activity": {"pre": "家中", "assembly": "校外活动集合点", "activity": "校外活动场地",
                       "lunch": "校外活动场地", "free": "校外活动场地", "return": "回家路上", "after": "家中"},
    "typhoon": {"morning": "家中", "morning_home": "家中", "lunch": "家中", "afternoon": "家中",
                "evening": "家中", "night": "自己的房间", "sleep": "卧室"},
    "sick_leave": {"morning": "卧室", "rest_am": "卧室", "lunch": "家中", "rest_pm": "卧室",
                   "evening": "家中", "night": "自己的房间", "sleep": "卧室"},
}
_HOLIDAY = {"morning": "家中", "late_morning": "家中", "lunch": "家中",
            "afternoon": "家中", "evening": "家中", "night": "自己的房间"}
_PERIOD = re.compile(r"第[一二三四五六七八九十、，和至到\d]+节")


def phase_location(phase: dict, template_id: str = "") -> str:
    explicit = phase.get("location")
    if isinstance(explicit, str) and explicit.strip():
        return explicit.strip()
    key = phase.get("phase_id") or phase.get("id")
    label, event = phase.get("label", ""), phase.get("event", "")
    text = f"{label or ''}{event or ''}"
    itinerary = _HOLIDAY if template_id in {"holiday_alone", "holiday_companion"} else _ITINERARIES.get(template_id, {})
    planned = itinerary.get(key, "")
    if "排练" in text:
        return "练音室"
    if area(planned) == "school" and planned != "月之森教室":
        for detail, place in (("天台", "月之森天台"), ("花坛", "月之森花坛"), ("图书馆", "月之森图书馆"),
                              ("琴房", "月之森琴房"), ("教室", "月之森教室"), ("食堂", "月之森食堂")):
            if detail in text:
                return place
    if key == "after_school" or planned == "家中":
        for detail, place in (("园艺店", "园艺店"), ("书店", "书店"), ("乐器行", "乐器行"),
                              ("值日", "月之森教室"), ("园艺部", "月之森园艺部")):
            if detail in text:
                return place
    if planned:
        return planned
    if re.search(r"通学|通勤|路上|赶路|回家", text):
        return "通学路上"
    if _PERIOD.search(text) or re.search(r"上课|课堂|自习|教室|下午课", text):
        return "月之森教室"
    if re.search(r"学校|校内|放学后", text):
        return "月之森"
    if re.search(r"睡前|熟睡|睡眠|睡着", text):
        return "卧室"
    return ""


def phase_status(phase: dict, is_free: bool) -> str:
    text = f"{phase.get('label') or ''}{phase.get('event') or ''}"
    if area(phase_location(phase)) == "home" and re.search(r"熟睡|睡眠中|睡觉|睡着|继续睡|午睡|睡午觉", text):
        return "sleeping"
    if not is_free:
        return "busy"
    return "break" if re.search(r"课间|午休", text) else "free"
