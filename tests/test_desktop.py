"""桌宠目录、设置、子进程收尾与 API；不在测试中启动真实 GUI。"""
from __future__ import annotations

import io
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.admin.api import get_context
from app.admin.desktop_api import router
from app.desktop.catalog import DEFAULTS, catalog, load, normalize, save
from app.desktop.manager import DesktopPet


def test_local_outfits_and_missing_assets(tmp_path):
    from app.desktop.catalog import model_root

    assert load(tmp_path)["enabled"] is False
    root = model_root({}, tmp_path)
    assert root == tmp_path / "live2d"
    folder = root / "adv_live2d_mutsumi_007_library_vest_01"
    folder.mkdir(parents=True)
    refs = {"Moc": "body.moc3", "Textures": ["texture.png"],
            "Motions": {"idle": [{"File": "idle.json"}]},
            "Expressions": [{"Name": "happy", "File": "happy.json"}]}
    (folder / "outfit.model3.json").write_text(json.dumps({"FileReferences": refs}), encoding="utf8")
    for file in ("body.moc3", "texture.png", "idle.json", "happy.json"):
        (folder / file).touch()
    catalog.cache_clear()  # Match the rescan after installing a model.
    item, = catalog(root)
    assert item["label"] == "图书馆针织背心 · 长裙"
    assert item["motions"][0]["group"] == "idle"
    assert item["expressions"] == ["happy"]
    assert item["missing"] == []
    (folder / "texture.png").unlink()
    catalog.cache_clear()
    assert catalog(root)[0]["missing"] == ["texture.png"]


def test_settings_roundtrip_preserves_position_and_topmost(tmp_path):
    values = normalize({"scale": 1.3, "x": -1234, "y": 77})
    save(tmp_path, values)
    assert load(tmp_path) == values
    assert values["topmost"] is True
    assert not (tmp_path / "desktop_pet.json.tmp").exists()


@pytest.mark.parametrize("patch", [{"model": "../../other"}, {"scale": float('nan')}, {"scale": 0}, {"fps": 500}, {"topmost": "false"}])
def test_invalid_settings_rejected(patch):
    with pytest.raises((ValueError, TypeError)):
        normalize(patch)


def test_invalid_patch_does_not_overwrite_saved_config(tmp_path):
    pet = DesktopPet(tmp_path)
    pet.update({"x": 88})
    with pytest.raises(ValueError):
        pet.update({"scale": 0})
    assert load(tmp_path)["x"] == 88
    assert load(tmp_path)["scale"] == 1.0


async def test_stop_only_closes_owned_process(tmp_path):
    class Process:
        def __init__(self):
            self.stdin = io.StringIO()
            self.done = False
        def poll(self):
            return 0 if self.done else None
        def wait(self, timeout):
            self.done = True
            return 0
    pet = DesktopPet(tmp_path)
    process = Process()
    pet.process = process
    await pet.stop()
    assert process.done and process.stdin.closed


def test_backups_include_desktop_config():
    from app.memory.recovery import FILE_NAMES
    assert "desktop_pet.json" in FILE_NAMES


def test_reaction_preview_api_validates_emotion_and_uses_existing_auth(tmp_path):
    pet = DesktopPet(tmp_path)
    sent = []
    pet.command = lambda action, **values: sent.append((action, values)) or True
    context = SimpleNamespace(desktop=pet, settings=SimpleNamespace(data_dir=tmp_path, admin_token=""), _stopping=False)
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_context] = lambda: context
    with TestClient(app) as client:
        assert client.post('/api/desktop/command', json={'action': 'preview', 'emotion': 'happy'}).status_code == 200
        assert sent[-1] == ('react', {'packet': {'kind': 'preview', 'emotion': 'happy', 'gesture': ''}})
        assert client.post('/api/desktop/command', json={'action': 'preview', 'emotion': 'not-an-emotion'}).status_code == 400
        pet.command = lambda *_args, **_kwargs: False
        assert client.post('/api/desktop/command', json={'action': 'preview', 'emotion': 'sad'}).status_code == 409


def test_reaction_contact_api_rejects_unknown_or_unhashable_contact(tmp_path):
    pet = DesktopPet(tmp_path)
    pet.config['enabled'] = False
    bridge = SimpleNamespace(targets=lambda: [{'value': 'private:1', 'label': '测试'}],
                             info=lambda: {}, sync=lambda: None)
    context = SimpleNamespace(desktop=pet, desktop_bridge=bridge, settings=SimpleNamespace(data_dir=tmp_path, admin_token=""), _stopping=False)
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_context] = lambda: context
    with TestClient(app) as client:
        for value in ('private:999', {'bad': True}):
            assert client.put('/api/desktop', json={'values': {'reaction_contact': value}}).status_code == 400
        assert client.put('/api/desktop', json={'values': {'reaction_contact': 'private:1', 'auto_react': False}}).status_code == 200
        assert load(tmp_path)['reaction_contact'] == 'private:1'


def test_web_command_validates_motion_for_current_outfit(tmp_path):
    folder = tmp_path / "live2d" / DEFAULTS["model"]
    folder.mkdir(parents=True)
    refs = {"Moc": "sample.moc3", "Motions": {"idle": [{"File": "idle.json"}]}}
    (folder / "sample.model3.json").write_text(json.dumps({"FileReferences": refs}), encoding="utf8")
    (folder / "sample.moc3").touch()
    (folder / "idle.json").write_text("{}", encoding="utf8")
    pet = DesktopPet(tmp_path)
    sent = []
    pet.command = lambda action, **values: sent.append((action, values)) or True
    context = SimpleNamespace(desktop=pet, settings=SimpleNamespace(data_dir=tmp_path, admin_token=""), _stopping=False)
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_context] = lambda: context
    with TestClient(app) as client:
        state = client.get('/api/desktop').json()
        assert state["config"]["topmost"] is True
        assert len(state["models"]) == 1
        item = next(m for m in state["models"] if m['id'] == DEFAULTS['model'])
        first = item['motions'][0]
        assert client.post('/api/desktop/command', json={"action": "motion", **first}).status_code == 200
        assert client.post('/api/desktop/command', json={"action": "motion", "group": "missing"}).status_code == 400
        assert client.put('/api/desktop', json={"values": {"model": "../elsewhere"}}).status_code == 400
    assert sent[0][0] == 'motion'


def test_cubism_cache_formats_numbers_without_changing_strings():
    from app.desktop.assets import cubism_json
    body = {"number": 3.0169885551628584e-8, "text": 'keep 1e-08 and "quotes"', "small": -1e-20}
    raw = cubism_json(body)
    assert b'3.0169885551628584e-08' not in raw
    assert json.loads(raw) == body
    assert b'keep 1e-08' in raw
    assert b'\n' in raw


def test_cache_preserves_sources_and_invalidates_changed_motion(tmp_path):
    from app.desktop.assets import prepare_model
    source = tmp_path / "original"
    source.mkdir()
    (source / "model.moc3").write_bytes(b'MOC3')
    original = source / "move.motion3.json"
    original.write_text('{"Curves":[],"tiny":1e-08}', encoding='utf-8')
    model = source / "model.model3.json"
    model.write_text(json.dumps({"FileReferences": {"Moc": "model.moc3", "Motions": {"move": [{"File": original.name}]}}}), encoding='utf-8')
    item = {"id": "outfit", "path": str(model)}
    previous = {p.name: p.read_bytes() for p in source.iterdir()}
    cached = prepare_model(item, tmp_path / 'data')
    body = json.loads(cached.read_bytes())
    motion = Path(body['FileReferences']['Motions']['move'][0]['File'])
    assert json.loads(motion.read_bytes()) == json.loads(original.read_bytes())
    assert {p.name: p.read_bytes() for p in source.iterdir()} == previous
    assert Path(body['FileReferences']['Moc']).is_absolute()
    assert b'e-08' not in motion.read_bytes()
    original.write_text('{"Curves":[],"tiny":2e-08}', encoding='utf-8')
    prepare_model(item, tmp_path / 'data')
    assert json.loads(motion.read_bytes())['tiny'] == 2e-8


def test_game_mode_does_not_send_hide_or_pause(tmp_path):
    pet = DesktopPet(tmp_path)
    commands = []
    pet.command = lambda action, **kwargs: commands.append(action)
    pet.set_game_mode(True)
    assert pet.game_mode is True
    pet.set_game_mode(False)
    assert commands == ["budget", "budget"]


def test_animation_eyes_head_body_are_immediate_and_motion_has_priority():
    from app.desktop.animation import Animation
    class Model:
        def __init__(self):
            self.params = {}
            self.finished = True
            self.callbacks = None
        def StopAllMotions(self):
            self.finished = True
        def Drag(self, *args):
            pass
        def IsMotionFinished(self):
            return self.finished
        def StartMotion(self, group, index, priority, **callbacks):
            self.finished = False
            self.callbacks = callbacks
        def Update(self, delta=-1):
            if self.callbacks:
                self.callbacks['onStart']()
            self.params['ParamEyeBallX'] = 0.25
            self.params.update(ParamAngleX=2.0, ParamAngleY=3.0, ParamAngleZ=4.0, ParamBodyAngleX=1.0)
        def SetParamById(self, key, value):
            self.params[key] = value
        def AddParamById(self, key, value):
            self.params[key] += value
        def GetParamIds(self):
            return ['ParamAngleX', 'ParamAngleY', 'ParamAngleZ', 'ParamBodyAngleX']
        def GetParamDefaultById(self, key):
            return 0.0
        def GetParamValueById(self, key):
            return self.params[key]
    model = Model()
    player = Animation(model, {"motions": []}, lambda *_args, **_kwargs: None)
    player.update(360, 0, 360, 520, True)
    assert model.params['ParamEyeBallX'] == 1.0
    assert model.params['ParamEyeBallY'] == 1.0
    assert model.params['ParamAngleX'] == pytest.approx(2 / 3 + 7.5)
    assert model.params['ParamAngleY'] == pytest.approx(3 / 3 + 7.5)
    assert model.params['ParamAngleZ'] == pytest.approx(4 / 3 - 7.5)
    assert model.params['ParamBodyAngleX'] == pytest.approx(1 / 3 + 5)
    player.update(360, 0, 360, 520, True)
    assert model.params['ParamBodyAngleX'] == pytest.approx(1 / 3 + 5)  # 不累积漂移。
    player.play('wave', 0)
    player.update(360, 0, 360, 520, True)
    assert player.phase == 'playing'
    assert model.params['ParamEyeBallX'] == 0.25
    assert model.params['ParamAngleX'] == 2.0
    assert model.params['ParamBodyAngleX'] == 1.0
    model.callbacks['onFinish']()
    model.callbacks = None
    player.update(0, 520, 360, 520, True)
    assert model.params['ParamEyeBallX'] == -1.0
    assert model.params['ParamAngleX'] == pytest.approx(2 / 3 - 7.5)
    assert model.params['ParamBodyAngleX'] == pytest.approx(1 / 3 - 5)
    player.update(360, 0, 360, 520, False)
    assert model.params['ParamEyeBallX'] == 0.25
    assert model.params['ParamBodyAngleX'] == pytest.approx(1 / 3)


def test_motion_callbacks_do_not_keep_old_models_alive():
    import gc
    import weakref

    from app.desktop.animation import Animation
    model = SimpleNamespace(StopAllMotions=lambda: None, GetParamIds=lambda: [])
    callbacks = []
    model.StartMotion = lambda *_args, **values: callbacks.append(values)
    player = Animation(model, {"motions": []}, lambda *_args, **_kwargs: None)
    player.play('wave', 0)
    ref = weakref.ref(player)
    del player
    gc.collect()
    assert ref() is None
    callbacks[0]['onStart']()


def test_automatic_motion_runs_at_half_speed_and_manual_speed_is_unchanged(monkeypatch):
    from app.desktop.animation import Animation
    now = [1.0]
    monkeypatch.setattr('app.desktop.animation.time.monotonic', lambda: now[0])
    deltas = []
    model = SimpleNamespace(GetParamIds=lambda: [], StopAllMotions=lambda: None,
                            StartMotion=lambda *a, **kw: kw['onStart'](), Drag=lambda *a: None,
                            Update=deltas.append, IsMotionFinished=lambda: False)
    animation = Animation(model, {'motions': []}, lambda *a, **kw: None)
    animation.play('nod', 0, duration_scale=2)
    now[0] += .1
    animation.update(0, 0, 360, 520, False)
    assert deltas[-1] == pytest.approx(.05)
    animation.play('nod', 0)
    now[0] += .1
    animation.update(0, 0, 360, 520, False)
    assert deltas[-1] == pytest.approx(.1)


def test_idle_sway_uses_neutral_pose_and_preserves_face_and_manual_motion():
    from app.desktop.animation import Animation
    params = {}
    model = SimpleNamespace(
        GetParamIds=lambda: ['ParamAngleX', 'ParamEyeLOpen', 'ParamMouthOpenY'],
        GetParamDefaultById=lambda key: 5.0,
        Drag=lambda *_args: None,
        IsMotionFinished=lambda: False,
        Update=lambda delta=-1: params.update(ParamAngleX=11.0, ParamEyeLOpen=.8, ParamMouthOpenY=.4),
        GetParamValueById=lambda key: params[key],
        SetParamById=lambda key, value: params.update({key: value}),
    )
    player = Animation(model, {'motions': []}, lambda *_args, **_kwargs: None)
    player.update(180, 260, 360, 520, False)
    assert params == {'ParamAngleX': 7.0, 'ParamEyeLOpen': .8, 'ParamMouthOpenY': .4}
    player.manual = True
    player.phase = 'playing'
    player.update(180, 260, 360, 520, False)
    assert params['ParamAngleX'] == 11.0
