"""作息表：默认内容、覆盖日、边界与容错。"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from app.life.schedule import (
    DEFAULT_SCHEDULE,
    default_schedule,
    load_schedule,
    parse_schedule,
)


def _at(hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 10, 21, hour, minute)  # 周三


def _sat(hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 10, 24, hour, minute)  # 周六


class TestDefaults:
    def test_default_covers_24_hours(self) -> None:
        schedule = default_schedule()
        for moment in (_at(0, 0), _at(12, 30), _at(23, 59), _sat(3, 0)):
            slot = schedule.current(moment)
            assert slot.activity

    def test_weekday_morning_is_moonwood(self) -> None:
        slot = default_schedule().current(_at(9, 0))
        assert "月之森" in slot.location
        assert slot.is_free is False

    def test_wednesday_evening_is_piano_lesson(self) -> None:
        slot = default_schedule().current(_at(19, 0))
        assert "钢琴课" in slot.activity
        assert "琴房" in slot.location

    def test_saturday_morning_is_ballet(self) -> None:
        slot = default_schedule().current(_sat(10, 0))
        assert "芭蕾课" in slot.activity
        assert slot.is_free is False

    def test_late_night_is_sleep(self) -> None:
        assert "睡" in default_schedule().current(_at(2, 0)).activity

    def test_weekend_morning_is_home(self) -> None:
        slot = default_schedule().current(_sat(9, 0))
        assert "家" in slot.location or "阳台" in slot.location

    def test_no_horror_movie_anywhere(self) -> None:
        payload = json.dumps(DEFAULT_SCHEDULE, ensure_ascii=False)
        assert "恐怖" not in payload
        assert "舞蹈" in payload  # 芭蕾课确实在默认表里


class TestParsing:
    def test_bad_json_falls_back_without_raising(self, tmp_path: Path) -> None:
        path = tmp_path / "routine_schedule.json"
        path.write_text("{not json", encoding="utf-8")

        schedule = load_schedule(tmp_path)

        assert schedule.source == "default"
        assert schedule.current(_at(9, 0)).activity

    def test_incomplete_day_falls_back(self) -> None:
        schedule = parse_schedule(
            {"weekday": [{"start": "08:00", "end": "12:00", "activity": "课"}], "weekend": []}
        )
        assert schedule.source == "default"

    def test_missing_file_is_created(self, tmp_path: Path) -> None:
        schedule = load_schedule(tmp_path)
        assert schedule.source == "default"
        assert (tmp_path / "routine_schedule.json").exists()

    def test_custom_file_is_used(self, tmp_path: Path) -> None:
        payload = {
            "weekday": [
                {"start": "00:00", "end": "12:00", "activity": "睡觉", "location": "卧室"},
                {"start": "12:00", "end": "24:00", "activity": "做自己的事", "location": "房间"},
            ],
            "weekend": [
                {"start": "00:00", "end": "24:00", "activity": "在家", "location": "家"},
            ],
        }
        (tmp_path / "routine_schedule.json").write_text(
            json.dumps(payload, ensure_ascii=False), encoding="utf-8"
        )

        schedule = load_schedule(tmp_path)

        assert schedule.source == "file"
        assert schedule.current(_at(13, 0)).activity == "做自己的事"

    def test_override_only_covers_its_own_window(self) -> None:
        payload = json.loads(json.dumps(DEFAULT_SCHEDULE))
        payload["overrides"]["wed"] = [{"start": "10:00", "end": "11:00", "activity": "临时出门"}]
        schedule = parse_schedule(payload)

        assert schedule.current(_at(10, 30)).activity == "临时出门"
        # 覆盖窗口之外仍走基础表
        assert "上课" in schedule.current(_at(9, 0)).activity

    def test_malformed_override_is_dropped(self) -> None:
        payload = json.loads(json.dumps(DEFAULT_SCHEDULE))
        payload["overrides"]["wed"] = [{"start": "xx", "end": "11:00", "activity": "坏覆盖"}]
        schedule = parse_schedule(payload)

        assert "坏覆盖" not in schedule.current(_at(10, 30)).activity
