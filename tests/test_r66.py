import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from test_phase3_director_autonomy import add_event, at, response, rig  # noqa: F401

from app.companion import autonomy, initiative
from app.companion.capabilities import TakePhoto
from app.proactive import contact

# ruff: noqa: F811


def test_camera_contract():
    assert TakePhoto.model_validate({"idea": "她在弹吉他"}).shot_type == "portrait"
    assert not TakePhoto.model_validate({"type": "人像", "prompt": "弹吉他", "willing?": "false"}).willing
    with pytest.raises(ValueError):
        TakePhoto.model_validate({"shot_type": "unknown", "idea": "桌上"})
    with pytest.raises(ValueError):
        TakePhoto.model_validate({"shot_type": "selfie", "idea": "测试", "willing": "maybe"})


def free(ctx):
    ctx.settings.event_autonomy_enabled = ctx.settings.moments_enabled = True
    ctx.settings.autonomy_continuity = False
    ctx.time.now = next(at(h, 15) for h in (12, 18, 20, 21) if ctx.memory.role_snapshot(at(h, 15)).availability == "free")
    eid = add_event(ctx, "personal_moment", "看见阳台上一只瓢虫", ctx.time.now)
    ctx.memory.db.execute("UPDATE life_events SET shareable=1 WHERE id=?", (eid,))
    return eid


async def test_pass_contact_does_not_veto_read_or_post(rig):
    eid = free(rig)
    rig.settings.proactive_enabled = True
    rig._can_deliver = lambda: True
    owner = SimpleNamespace(key="private:42", world_id=rig.memory.world_id)
    rig.access = SimpleNamespace(owner=lambda: owner, proactive_targets=lambda: [owner], proactive_quota=lambda _: 8)
    contact.initialize(rig.memory, owner.key, rig.time.now, 0)
    rig.models.chat.side_effect = [response(action="pass", reason="不打扰"),
                                   response(action="pass", reason="休息一下"),
                                   response(action="text", id=eid, reason="想留念"),
                                   response(text="阳台上来了一只瓢虫。", wants_image=False)]
    await autonomy.cycle(rig)
    db = rig.memory.db
    assert json.loads(db.get_meta("autonomy:" + owner.world_id))["action"] == "pass"
    assert json.loads(db.get_meta("private-life:" + owner.world_id))["action"] == "pass"
    assert db.scalar("select count(*) from moments_posts") == 1, initiative.event_shares(rig.memory)
    assert not db.scalar("select count(*) from messages")
    await autonomy.cycle(rig)
    assert rig.models.chat.await_count == 4


async def test_no_repeated_share_decision_or_browsing_in_game(rig):
    free(rig)
    rig.models.chat.return_value = response(action="pass", reason="留着")
    rig.settings.resource_game_mode = True
    await autonomy.cycle(rig)
    rig.models.chat.assert_not_awaited()
    rig.settings.resource_game_mode = False
    await autonomy.cycle(rig)
    await autonomy.cycle(rig)
    assert rig.models.chat.await_count == 2
    assert initiative.event_shares(rig.memory)["checks"][0]["status"] == "略过"


async def test_interrupted_photo_does_not_claim_delivery(rig, monkeypatch):
    from app.companion.delivery import _send_photo
    from clients.sync.pictures import picture_path
    key = "a" * 64
    path = picture_path(rig.settings.data_dir, key)
    path.parent.mkdir(exist_ok=True, parents=True)
    path.write_bytes(b"test")
    sender = SimpleNamespace(send_segments=AsyncMock())
    assert not await _send_photo(sender, None, rig.settings, key, "照片", None, lambda: False)
    sender.send_segments.assert_not_awaited()
