"""确定性的生活阶段计算。只返回下一状态，不访问模型、网络或数据库。"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any


@dataclass
class Transition:
    index: int
    cycle: int
    progress: dict[str, Any]
    next_at: datetime | None
    note: str
    done: bool = False


def transition(
    *, key: str, title: str, mode: str, index: int, cycle: int,
    stages: list[Any], progress: dict[str, Any], boundary: datetime,
) -> Transition:
    """从原定边界推进一次；稳定的小变化决定会落入 progress 一起提交。"""
    data = dict(progress)
    data["version"] = 1
    plant = key == "cucumber" and mode == "cycle"
    outcome = int.from_bytes(hashlib.blake2s(f"{key}:{cycle}".encode(), digest_size=2).digest(), "big") % 32
    current = stages[index].name

    # 生长不顺只延迟一次。重启和分段补算都依据同一个周期决定。
    delay_key = f"delay:{cycle}:{index}"
    if plant and current == "长出真叶" and outcome < 6 and not data.get(delay_key):
        data[delay_key] = True
        data["adjustment"] = "长势缓慢，调整养护后再观察"
        return Transition(index, cycle, data, boundary + timedelta(days=2), f"{title}长势有些慢，调整养护，再观察两天。")

    next_index = index + 1
    if plant and current == "开花" and outcome == 0:
        next_index = len(stages) - 1
        data["outcome"] = "本轮未顺利结果，保留经验后休整"
    elif plant and current == "采摘" and not data.get("harvest_repeat"):
        next_index = next((i for i, stage in enumerate(stages) if stage.name == "结果"), next_index)
        data["harvest_repeat"] = 1

    if next_index >= len(stages):
        if mode != "cycle":
            return Transition(index, cycle, data, None, f"{title}的阶段都走完了：{current}", done=True)
        previous_outcome = str(data.get("outcome") or "完成一轮")
        data = {"version": 1, "previous_outcome": previous_outcome, "cycle_started_at": boundary.isoformat(timespec="seconds")}
        if plant:
            data["object_cycle"] = cycle + 1
            if "未顺利结果" in previous_outcome:
                data["adjustment"] = "沿用上一轮经验，先观察长势再调整养护"
        return Transition(
            0, cycle + 1, data, boundary + timedelta(days=stages[0].days),
            f"{title}上一轮已结束，开始第 {cycle + 1} 轮：{stages[0].name}。旧经历和名字保留。",
        )

    stage = stages[next_index]
    if plant and current == "采摘" and stage.name == "结果":
        note = f"{title}采摘后继续照料这一株，等下一批结果。"
    elif plant and str(data.get("outcome") or "") and stage.name == "休整":
        note = f"{title}这轮结果不顺，先休整，再重新种。"
    else:
        note = f"{title}：从「{current}」到「{stage.name}」"
    return Transition(next_index, cycle, data, boundary + timedelta(days=stage.days), note)
