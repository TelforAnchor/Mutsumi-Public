"""聊天表现联动的语义、分区、优先级与计时，不启动 GUI 或云端模型。"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.desktop.bridge import DesktopBridge
from app.desktop.reaction_player import ReactionPlayer
from app.desktop.reactions import EMOTIONS, gesture_for, mood_emotion, reply_signal
from app.llm.output import CharacterReply


class Model:
    def __init__(self):
        self.values = dict.fromkeys(
            [
                "ParamMouthForm",
                "ParamEyeLSmile",
                "ParamEyeRSmile",
                "ParamAngleX",
                "ParamAngleY",
                "ParamAngleZ",
            ],
            0.0,
        )
        self.expression = ""

    def GetParamIds(self):
        return list(self.values)

    def GetParamDefaultById(self, _name):
        return 0.0

    def GetParamMinById(self, _name):
        return -1.0

    def GetParamMaxById(self, _name):
        return 1.0

    def GetParamValueById(self, name):
        return self.values[name]

    def SetParamById(self, name, value):
        self.values[name] = value

    def AddParamById(self, name, value):
        self.values[name] += value

    def SetExpression(self, name):
        self.expression = name

    def ResetExpression(self):
        self.expression = ""


class Animation:
    def __init__(self):
        self.manual = False
        self.calls = []
        self.stops = 0

    def play(self, group, index, **kwargs):
        self.manual = True
        self.duration_scale = kwargs.get("duration_scale", 1)
        self.calls.append((group, index))

    def stop(self):
        self.manual = False
        self.stops += 1


def player(*, stage=False):
    now = [100.0]
    model, animation = Model(), Animation()
    scene = ReactionPlayer(lambda *_args, **_kwargs: None, clock=lambda: now[0])
    item = {
        "expressions": [] if stage else ["exp_smile01.exp3", "exp_sad01.exp3"],
        "motions": []
        if stage
        else [{"group": name, "index": 0} for name in ("mtn_smile01_C", "mtn_sad01_C", "mtn_nod01_C")],
    }
    scene.bind(model, item, animation)
    return scene, model, animation, now, item


@pytest.mark.parametrize("emotion", EMOTIONS)
def test_uses_reply_emotion_without_sending_private_text(emotion):
    signal = reply_signal(CharacterReply(emotion=emotion, inner_thought="private reasoning"), "这是一段回复")
    assert signal == {"kind": "chat", "emotion": emotion, "gesture": ""}


def test_discussed_sadness_does_not_become_a_crying_action():
    signal = reply_signal(CharacterReply(emotion="worried", text="别哭，我在。"), "别哭，我在。")
    assert signal["emotion"] == "worried" and signal["gesture"] == ""
    assert gesture_for("没有点头") == ""
    assert gesture_for("不禁微笑") == "smile"
    assert reply_signal(CharacterReply(), "（点了点头）嗯。")["gesture"] == "nod"


def test_mood_ignores_expired_short_term_emotions():
    state = SimpleNamespace(mood=-30, sub_mood="开心", remaining_turns=0, intensity=60)
    assert mood_emotion(state) == "sad"
    state.remaining_turns = 2
    assert mood_emotion(state) == "happy"


def test_chat_changes_expression_and_repeated_emotion_does_not_spam_motion():
    scene, model, animation, now, _ = player()
    scene.receive({"kind": "chat", "emotion": "happy"})
    scene.before_update(True)
    assert model.expression == "exp_smile01.exp3"
    assert animation.calls == [("mtn_smile01_C", 0)]
    now[0] += 1
    scene.receive({"kind": "chat", "emotion": "happy"})
    scene.before_update(True)
    assert len(animation.calls) == 1
    scene.receive({"kind": "chat", "emotion": "sad"})
    scene.before_update(True)
    assert model.expression == "exp_sad01.exp3"
    assert not animation.manual  # 新情绪终止旧自动动作，冷却期间只更新表情。
    assert len(animation.calls) == 1
    now[0] += 12
    scene.receive({"kind": "chat", "emotion": "sad", "gesture": "nod"})
    scene.before_update(True)
    assert animation.calls[-1] == ("mtn_nod01_C", 0)


def test_expired_chat_returns_to_mood_without_triggering_another_motion():
    scene, model, animation, now, _ = player()
    scene.receive({"kind": "mood", "emotion": "sad", "world": "private:1"})
    scene.receive({"kind": "chat", "emotion": "happy", "world": "private:1"})
    scene.before_update(True)
    assert animation.duration_scale == 2
    now[0] += 10
    scene.before_update(True)
    assert not animation.manual
    now[0] += 31
    scene.before_update(True)
    assert model.expression == "exp_sad01.exp3"
    assert scene.status()["reactionMode"] == "mood"
    assert len(animation.calls) == 1


def test_mood_change_moves_once_and_keeps_expression():
    scene, model, animation, now, _ = player()
    scene.receive({"kind": "mood", "emotion": "happy"})
    scene.before_update(True)
    assert animation.calls == [("mtn_smile01_C", 0)]
    now[0] += 13
    scene.receive({"kind": "mood", "emotion": "happy"})
    scene.before_update(True)
    assert animation.calls == [("mtn_smile01_C", 0)]
    assert model.expression == "exp_smile01.exp3"


def test_manual_control_is_never_interrupted_even_after_twenty_seconds():
    scene, model, animation, now, _ = player()
    scene.manual_override()
    animation.play("manual", 0)
    model.SetExpression("chosen_by_user")
    scene.receive({"kind": "chat", "emotion": "happy"})
    scene.before_update(True)
    now[0] += 21
    scene.before_update(True)
    assert scene.status()["reactionMode"] == "manual"
    assert model.expression == "chosen_by_user"
    assert animation.calls == [("manual", 0)]
    scene.before_update(False)
    assert animation.manual  # 关闭自动联动不能停止手动动作。


def test_stage_outfit_uses_face_parameters_and_gentle_gesture():
    scene, model, animation, now, _ = player(stage=True)
    scene.receive({"kind": "chat", "emotion": "happy"})
    scene.before_update(True)
    now[0] += 0.35
    scene.after_update()
    assert model.values["ParamMouthForm"] > 0
    assert model.values["ParamAngleY"] > 0
    assert not animation.calls


def test_rebinding_keeps_current_emotion_and_does_not_replay_gesture():
    scene, _model, animation, _now, item = player()
    scene.receive({"kind": "chat", "emotion": "happy"})
    scene.before_update(True)
    replacement = Model()
    scene.bind(replacement, item, animation)
    animation.manual = False
    scene.before_update(True)
    assert replacement.expression == "exp_smile01.exp3"
    assert len(animation.calls) == 1


def test_hidden_expired_signal_does_not_replay_on_show():
    scene, _model, animation, now, _ = player()
    scene.receive({"kind": "chat", "emotion": "happy"})
    now[0] += 41
    scene.before_update(True)
    assert not animation.calls
    assert scene.status()["reactionEmotion"] == "calm"


def test_explicit_preview_can_work_when_automatic_link_is_off():
    scene, model, _animation, now, _ = player()
    scene.receive({"kind": "preview", "emotion": "happy"})
    scene.before_update(False)
    assert model.expression == "exp_smile01.exp3"
    now[0] += 41
    scene.before_update(False)
    assert scene.status()["reactionMode"] == "disabled"
    assert model.expression == ""


def test_emotion_and_fallback_gesture_live_twice_as_long():
    scene, _model, _animation, now, _ = player(stage=True)
    scene.receive({"kind": "chat", "emotion": "happy"})
    scene.before_update(True)
    now[0] += 2
    scene.after_update()
    assert scene.status()["reactionMotion"]
    now[0] += 1
    assert not scene.status()["reactionMotion"]
    now[0] += 27
    scene.before_update(True)
    assert scene.status()["reactionEmotion"] == "happy"
    now[0] += 11
    scene.before_update(True)
    assert scene.status()["reactionMode"] == "mood"


class Pet:
    def __init__(self):
        self.config = {"auto_react": True, "reaction_contact": ""}
        self.process = object()
        self.running = True
        self.commands = []

    def status(self):
        return {"running": self.running}

    def command(self, action, **values):
        self.commands.append((action, values))
        return True


def bridge(tmp_path):
    contacts = [
        SimpleNamespace(key="private:1", world_id="one", label="甲", enabled=True),
        SimpleNamespace(key="private:2", world_id="two", label="乙"),
    ]
    store = SimpleNamespace(
        get=lambda kind, peer: contacts[0] if (kind, peer) == ("private", 1) else None,
        contacts=lambda **_kwargs: contacts,
        worlds=lambda **_kwargs: [SimpleNamespace(world_id="one"), SimpleNamespace(world_id="two")],
    )
    state = SimpleNamespace(mood=30)
    memory = SimpleNamespace(
        settings=SimpleNamespace(data_dir=tmp_path, allowed_users=[1]),
        role_snapshot=lambda: SimpleNamespace(character=state)
    )
    pet = Pet()
    return DesktopBridge(pet, store, memory), pet, state


def test_bridge_scopes_to_bound_owner(tmp_path):
    link, pet, _ = bridge(tmp_path)
    reply = CharacterReply(emotion="happy", text="正文不会进入桌宠管道")
    link.reply(reply, "private:2", "two", reply.text)
    link.reply(reply, "private:1", "two", reply.text)
    assert not pet.commands
    link.reply(reply, "private:1", "one", reply.text)
    assert [v["packet"]["kind"] for _a, v in pet.commands] == ["mood", "chat"]
    assert "正文" not in str(pet.commands)
    assert pet.commands[-1][1]["packet"]["world"] == "private:1"


def test_bridge_does_not_auto_start_and_deduplicates_base_sync(tmp_path):
    link, pet, state = bridge(tmp_path)
    pet.running = False
    link.sync()
    assert not pet.commands
    pet.running = True
    link.sync()
    link.sync()
    assert len(pet.commands) == 1
    state.mood = -30
    link.sync()
    assert pet.commands[-1][1]["packet"]["emotion"] == "sad"
    pet.process = object()
    link.sync()
    assert len(pet.commands) == 3
    pet.config["reaction_contact"] = "private:999"
    link.sync()
    assert pet.commands[-1][1]["packet"]["world"] == "private:1"
    assert link.target().key == "private:1"
