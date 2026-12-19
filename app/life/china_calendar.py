"""国务院年度调休表；农历节日按中国农历平月折算至 2050 年。"""

import json
from datetime import date
from functools import lru_cache
from pathlib import Path

# 国办发明电〔2025〕7号、〔2026〕10号。范围两端都包含。
SCHEDULES = {
    2026: (
        [("01-01","01-03","元旦"), ("02-15","02-23","春节"), ("04-04","04-06","清明节"),
         ("05-01","05-05","劳动节"), ("06-19","06-21","端午节"), ("09-25","09-27","中秋节"),
         ("10-01","10-07","国庆节")],
        {"01-04","02-14","02-28","05-09","09-20","10-10"},
    ),
    2027: (
        [("01-01","01-03","元旦"), ("02-05","02-13","春节"), ("04-03","04-05","清明节"),
         ("05-01","05-05","劳动节"), ("06-09","06-09","端午节"), ("09-15","09-15","中秋节"),
         ("10-01","10-07","国庆节")],
        {"01-31","02-14","05-08","09-26","10-09"},
    ),
}
FESTIVALS = {
    "除夕":"她想在今天把琴弦擦干净，给旧年做个收尾。",
    "春节（正月初一）":"她把新年的第一句问候想得很认真。",
    "七夕节":"看不看得见星星要等天黑；她倒已经想好，想把哪一段旋律弹给在意的人听。",
    "元宵节":"说起汤圆，她喜欢咬开前先让热气散一散。",
    "端午节":"她对粽叶拆开时留下的折痕很感兴趣。",
    "中秋节":"她想等入夜再看看窗外，月亮能不能看清还要看天气。",
    "重阳节":"今天适合惦记一下家里的长辈。",
}
LUNAR_DAYS_OFF = {"除夕","春节（正月初一）","正月初二","正月初三","端午节","中秋节"}


@lru_cache(maxsize=1)
def lunar_dates():
    return json.loads(Path(__file__).with_name("lunar_festivals.json").read_text(encoding="utf-8"))


def holiday_entry(day: date) -> dict:
    md = day.strftime("%m-%d")
    notes = []
    entry = {}
    for name, when in lunar_dates().get(str(day.year), {}).items():
        if md == when:
            notes.append(name + "。" + FESTIVALS.get(name, ""))
            if name in LUNAR_DAYS_OFF:
                entry["date_type"] = "节假日"
    ranges, workdays = SCHEDULES.get(day.year, ([], set()))
    for start, end, name in ranges:
        if start <= md <= end:
            entry["date_type"] = "节假日"
            notes.append(name + "假期。")
            break
    if md in workdays:
        entry["date_type"] = "上学日"
        notes.append("周末调休补班，今天按上学日安排。")
    if day.year in (2026, 2027) and md == "04-05":
        notes.append("今天是清明正日。")
    if notes:
        entry["occasion"] = "".join(notes)
    return entry
