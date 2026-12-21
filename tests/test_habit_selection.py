import json
from datetime import datetime
from types import SimpleNamespace

import pytest
import test_contact_chain as contact
from test_adaptation import _evidence, _payload
from test_contact_chain import NOW, decision

from app.life.timeline import decision as role_decision
from app.memory.adaptation import AdaptationStore
from app.memory.archive import write_raw_archive
from app.memory.habit_selection import choose

rig = contact.rig


@pytest.mark.parametrize(
    "answer,count",
    [
        ([], 0),
        ([1, 2], 2),
        ([2, 2], 1),
        ([1, 2, 3], 0),
        ([1, 2, 3, 4], 0),
        ([1, 2, 3, 4, 5], 0),
        ([99], 0),
        ([True], 0),
    ],
)
async def test_bounded_selection_is_read_only_and_reused_in_tools(rig, answer, count):
    stack, models, _, _ = rig
    store = AdaptationStore(stack.db, stack.world_id)
    for i in range(13):
        store.create_manual({**_payload([]), "behavior": f"第{i}种反应"}, activate=True)
    before = store.snapshot()
    models.script = [json.dumps({"ids": answer})]
    with role_decision(stack, NOW):
        block = await choose(stack, "今天练琴碰到什么困难？", mode="回复")
        assert block.count("\n- 当") == count
        assert stack.habits_block() == block
        assert await choose(stack, "换个输入再查也不能多拿两条", mode="工具") == block
        packet = json.loads(models.calls[0][1]["content"])
        assert packet["role"]["event_cursor"] == stack.role_snapshot().event_cursor
        assert len(models.calls) == 1
    assert stack.habits_block() == "" and store.snapshot() == before


async def test_actual_contact_chain_prompt(rig):
    stack, models, planner, sender = rig
    habits = AdaptationStore(stack.db, stack.world_id)
    habits.create_manual(_payload([]), activate=True)
    habits.create_manual({**_payload([]), "trigger": "睡前", "behavior": "不相关的晚安习惯"}, activate=True)
    models.script = ['{"ids":[1]}', decision(False, "")]
    await planner.run_once(conversation_id="private:1", last_user_at=None, send=True)
    assert len(models.calls) == 2 and not sender.sent
    assert (
        "多讲一句" in models.calls[1][0]["content"]
        and "不相关的晚安习惯" not in models.calls[1][0]["content"]
    )


async def test_equivalent_candidate_attaches_sources_without_changing_manual_habit(db, store, tmp_path):
    habits = AdaptationStore(db, "default")
    item = habits.create_manual(_payload([]), activate=True)
    ev = _evidence(store, tmp_path)
    proposed = {**_payload(ev), "behavior": "可以多说一点卡壳的地方。"}
    replies = iter(
        [
            {"candidate": proposed},
            {"recurring": True, "supports": [e["episode_id"] for e in ev], "same_id": item["id"]},
        ]
    )

    async def chat(*args, **kw):
        return SimpleNamespace(text=json.dumps(next(replies)))

    result = await habits.review(SimpleNamespace(is_available=lambda _: True, chat=chat), data_dir=tmp_path)
    assert result["status"] == "maintained" and result["maintenance"]["corroborated"] == 3
    (only,) = habits.snapshot()["items"]
    assert only["behavior"] == item["behavior"] and only["evidence"] == [] and only["status"] == "active"
    assert [e["user_quote"] for e in only["corroboration"]] == [e["user_quote"] for e in ev]


async def test_one_off_excluded_even_when_quote_omits_limitation(db, store, tmp_path):
    habits = AdaptationStore(db, "default")
    evidence = []
    for n in range(1, 4):
        now = datetime(2026, 11, n, 16)
        quote = "晚安的时候发条语音吧。"
        ref = write_raw_archive(
            tmp_path,
            store.world_id,
            [
                SimpleNamespace(
                    id=n, role="user", content="只限这一次。" + quote, name="用户", iso=now.isoformat()
                )
            ],
            now=now,
        )
        eid = store.add_episode(
            day=str(now.date()),
            time_of_day="下午",
            title="道别",
            summary="临时请求",
            source="compression",
            raw_archive_ref=ref,
        )
        evidence.append({"episode_id": eid, "user_quote": quote})

    class Models:
        def is_available(self, name):
            return True

        async def chat(self, *args, **kw):
            return SimpleNamespace(text=json.dumps({"candidate": _payload(evidence)}))

    result = await habits.review(Models(), data_dir=tmp_path)
    assert result["status"] == "unchanged" and not habits.snapshot()["items"]
