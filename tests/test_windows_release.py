"""Sandbox the release build and check the public data allowlist."""
import json
import os
from pathlib import Path

from clients.windows import build as windows


def test_windows_first_and_repeat_build_only_package_fresh_assets(tmp_path, monkeypatch):
    life = tmp_path / "app/life"
    life.mkdir(parents=True)
    for name in windows.LIFE_FILES:
        (life / name).write_text('{"10-31":{"occasion":"private"}}', encoding="utf8")
    (life / "notes.json").write_text("{}", encoding="utf8")
    work = tmp_path / "var/companion-build"
    stages = []

    def check_bundle(args, *, cwd, check, env):
        assert cwd == tmp_path and check
        assert Path(args[args.index("--distpath") + 1]).is_dir()
        assets = next(x for x in args if x.endswith(os.pathsep + "app/life"))
        stage = Path(assets.removesuffix(os.pathsep + "app/life"))
        stages.append(stage)
        assert {p.name for p in stage.iterdir()} == set(windows.LIFE_FILES)
        calendar = json.loads((stage / "life_calendar.json").read_text("utf8"))
        assert calendar["10-31"]["occasion"] == "万圣节前夜。"

    monkeypatch.setattr(windows.subprocess, "run", check_bundle)
    windows.build(tmp_path)
    stale = work / "public-life"
    stale.mkdir(exist_ok=True)
    (stale / "removed.json").write_text("{}")
    windows.build(tmp_path)
    assert len(set(stages)) == 2 and all(not path.exists() for path in stages)
    assert (stale / "removed.json").exists()
    assert "private" in (life / "life_calendar.json").read_text("utf8")
