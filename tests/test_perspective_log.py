"""数据透视日志的按天滚动。

它只在启动时滚一次的话，bot 连着跑几天，文件就一路长下去、没有上限。
"""

from __future__ import annotations

import os
from datetime import datetime, timedelta
from pathlib import Path

from app.core.logging import PerspectiveLog


def _age_file(path: Path, days: int) -> None:
    stamp = (datetime.now() - timedelta(days=days)).timestamp()
    os.utime(path, (stamp, stamp))


class TestRotation:
    def test_rotates_on_first_record_of_a_new_day(self, tmp_path: Path) -> None:
        path = tmp_path / "小睦_数据透视日志.txt"
        path.write_text("昨天写的内容\n", encoding="utf-8")
        _age_file(path, days=1)

        log = PerspectiveLog(path, keep_days=14)
        # 模拟「进程跨天了」：内部记的日期还是昨天
        log._day = (datetime.now() - timedelta(days=1)).date()  # noqa: SLF001

        log.record("日常聊天", body="今天的内容")

        # 滚动出来的归档文件里应当是旧内容，新文件里是刚写的内容
        archived_candidates = list(tmp_path.glob("小睦_数据透视日志.*.txt"))
        assert archived_candidates, "跨天没有滚动，日志会无限增长"
        assert any("昨天写的内容" in item.read_text(encoding="utf-8") for item in archived_candidates)
        assert "今天的内容" in path.read_text(encoding="utf-8")

    def test_same_day_record_does_not_rotate(self, tmp_path: Path) -> None:
        path = tmp_path / "log.txt"
        log = PerspectiveLog(path, keep_days=14)

        log.record("日常聊天", body="第一条")
        log.record("日常聊天", body="第二条")

        assert not list(tmp_path.glob("log.*.txt"))
        assert "第二条" in path.read_text(encoding="utf-8")
