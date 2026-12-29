"""Synthetic R76 contracts. No provider or live delivery."""
from datetime import datetime, timedelta
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest
from test_phase3_director_autonomy import response
import test_phase3_director_autonomy

from app.admin import memory_api, proactive_api
from app.companion import autonomy, interaction

rig = test_phase3_director_autonomy.rig
NOW = datetime.fromisoformat("2026-12-29T18:02:00+08:00")


def edge(label, event, *, item=None, **updates):
    role = NS(phase={"label": label, "event": event, "start": "18:00"},
              scene={"scene": "together", "shared": {"items": [item] if item else []}},
              availability="free", plan={})
    role.phase.update(updates)
    return interaction.opportunity(role, NOW, NS(contact_life_enabled=True))[-2]


@pytest.mark.parametrize("label,event,expected", [
    ("晚餐", "蒸鱼", "正在晚餐"), ("自由安排", "一起吃晚饭", "正在晚饭"),
    ("自由安排", "一起蒸鱼", "正在做饭"), ("自由安排", "吃完晚饭去散步", ""),
    ("晚餐", "已经吃过了", ""), ("一起吃晚饭", "取消", ""),
    ("自由安排", "研究蒸鱼食谱", ""), ("自由安排", "明天一起做饭", ""),
])
def test_effective_meal(label, event, expected):
    assert edge(label, event) == expected
    assert not edge(label, event, interrupted=True)


def test_shared_window_and_suppression():
    item = dict(title="一起做饭", start=(NOW + timedelta(minutes=10)).isoformat(),
                end=(NOW + timedelta(hours=1)).isoformat(), state="待开始")
    assert edge("休息", "看书", item=item) == "临近做饭"
    for field in ("asked", "quiet", "notice"):
        assert not edge("晚饭", "下厨", item={**item, field: True})
    assert not edge("休息", "看书", item={**item, "end": NOW.isoformat()})


async def test_private_pass_can_resume_once_and_is_visible_without_private_inputs(rig):
    rig.settings.event_autonomy_enabled = True
    rig.settings.schedule_reading_enabled = True
    rig.settings.life_schedule_enabled = True
    rig.models.chat.side_effect = [response(action="pass", next_minutes=2), response(action="pass", next_minutes=2)]
    assert await autonomy.check(rig, lane="private") == "pass"
    assert "等待" in await autonomy.check(rig, lane="private")
    rig.time.now += timedelta(minutes=2)
    assert await autonomy.check(rig, lane="private") == "pass"
    rig.time.now += timedelta(minutes=2)
    assert "等待" in await autonomy.check(rig, lane="private")
    report = proactive_api._activity_report(rig, rig.memory, rig.time.now, {}, {})
    assert report["readingOffered"] == 2 and not report["readingSelected"]
    assert not report["privateReturn"]
    assert all(r["group"] == "自主生活" and "topic" not in r for r in report["timeline"])


async def test_blind_no_delivery_or_calls_for_empty(monkeypatch):
    chat = AsyncMock(return_value=NS(text="answer"))
    ctx = NS(models=NS(chat=chat))
    hit = dict(debug=dict(refs=[]), block="unique_material")
    monkeypatch.setattr(memory_api, "debug_recall", AsyncMock(return_value=hit))
    payload = memory_api.RecallTrial(query="还记得吗")
    assert (await memory_api.blind_recall(ctx, payload))["empty"]
    chat.assert_not_called()
    hit["debug"]["refs"] = [{"kind": "episode", "id": 1}]
    trial = await memory_api.blind_recall(ctx, payload)
    assert chat.await_count == 2
    for i, call in enumerate(chat.await_args_list):
        assert ("unique_material" in call.args[1][-1]["content"]) == (trial["withMemory"] == i)
        assert call.kwargs["retries"] == 0
