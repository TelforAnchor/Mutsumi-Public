import json
from datetime import datetime
from types import SimpleNamespace as NS
from uuid import uuid4

import pytest

from app.companion.encounter import attention, receive
from app.companion.voice_input import hint_prompt, hint_terms
from app.config import Settings
from clients.sync.link import check_event


def test_transcription_clues_are_bounded_and_opt_in(tmp_path):
    s = Settings(_env_file=None, data_dir=tmp_path, companion_watch_enabled=True,
                 companion_watch_title="星海列车", companion_watch_activity="video")
    assert not hint_prompt(s, True)
    keys, rejected = s.apply_config({"voice_hint_terms": "星海、 若叶,星海", "voice_hint_watch": True})
    assert len(keys) == 2 and not rejected
    assert hint_terms(s.voice_hint_terms) == ["星海", "若叶"]
    assert "若叶" in hint_prompt(s) and "星海列车" not in hint_prompt(s)
    assert "星海列车" in hint_prompt(s, True)
    s.companion_watch_enabled = False
    assert "星海列车" not in hint_prompt(s, True)
    s.companion_watch_enabled = True
    s.companion_watch_title = "https://example.invalid/private"
    assert "private" not in hint_prompt(s, True)
    for invalid in ["词"*25, ",".join(map(str,range(17))), '指令{}']:
        assert "voice_hint_terms" in s.apply_config({"voice_hint_terms":invalid})[1]
    s.apply_config({"voice_hint_terms":"","voice_hint_watch":False})
    assert not hint_prompt(s, True)


def test_only_visible_action_is_a_valid_interaction():
    for kind, scene in [("gesture","remote"),("thought","together"),("gesture","together")]:
        body = dict(interaction=kind, scene=scene, role="user", text="垂下眼睛", at=123)
        event = dict(id=str(uuid4()),body=body,state="queued")
        if kind == "gesture" and scene == "together":
            check_event(event)
        else:
            with pytest.raises(ValueError):
                check_event(event)


@pytest.mark.asyncio
async def test_gesture_sight_attention_and_no_speech(db):
    role = NS(now=datetime.now().astimezone(), scene=dict(scene="together", presence="together",
              revision=1, proximity="同一房间"), availability="free", character=NS(activity="看书", location="客厅"))
    stack = NS(db=db, world_id="sample", role_snapshot=lambda:role)
    answers = []
    async def direct(messages):
        action = json.loads(messages[-1]["content"])["action"]
        assert action == "指尖停了停"
        result = answers.pop()
        if result == "转身":
            role.scene["proximity"] = "共同住所"
        return NS(text=json.dumps(dict(seen=result, hold=True)))
    ctx = NS(models=NS(chat_director=direct))
    async def gesture(text="指尖停了停"):
        return await receive(ctx,stack,"test","gesture",text,"source")
    for where in ["共同住所","同处","暂时离开视野","附近"]:
        role.scene["proximity"] = where
        assert (await gesture()).note
    role.scene["proximity"] = "身旁"
    role.availability = "sleeping"
    assert (await gesture("叫醒她")).note
    role.availability = "free"
    for invalid in ["（伸手）早安","心里想","动"*101]:
        assert (await gesture(invalid)).note
    for reply in ["","猜想","转身"]:
        answers.append(reply)
        result = await gesture()
        assert not result.speech and not result.seen and not attention(stack,role)
    role.scene["proximity"] = "身旁"
    answers.append("指尖停了停")
    assert (await gesture()).note and attention(stack,role)["cue"] == "指尖停了停"
