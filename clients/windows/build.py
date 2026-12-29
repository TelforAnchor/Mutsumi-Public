"""Build the distributable desktop runtime with the public data allowlist."""
import json
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

LIFE_FILES = ("life_calendar.json", "life_templates.json", "lunar_festivals.json")


def build(root: Path) -> None:
    work = root / "var/companion-build"
    release = work / "release"
    release.mkdir(parents=True, exist_ok=True)
    deps = str(work / "builddeps")
    # Keep stale or concurrent builds out of the packaged app/life directory.
    with TemporaryDirectory(prefix="public-life-", dir=work) as folder:
        staged = Path(folder)
        for name in LIFE_FILES:
            data = json.loads((root / "app/life" / name).read_text("utf8"))
            if name == "life_calendar.json":
                data["10-31"]["occasion"] = "万圣节前夜。"
            (staged / name).write_text(json.dumps(data, ensure_ascii=False), encoding="utf8")
        args = [
            sys.executable, "-m", "PyInstaller", "--noconfirm", "--windowed", "--name", "MutsumiCompanion", "--onedir",
            "--paths", str(root), "--paths", deps, "--distpath", str(release), "--workpath", str(work / "pyi"),
            "--specpath", str(work), "--add-data", str(staged) + os.pathsep + "app/life",
            "--icon", str(root / "app/admin/companion_art/icons/app.ico"),
        ]
        for source, target in (
            ("app/memory/schema.sql", "app/memory"),
            ("app/admin/companion.html", "app/admin"),
            ("app/admin/picture-editor.html", "app/admin"),
            ("app/admin/companion_art", "app/admin/companion_art"),
            ("app/desktop/companion-stage.html", "app/desktop"),
            ("app/admin/static", "app/admin/static"),
            ("app/persona/*.md", "app/persona"),
            ("app/persona/style_cards.json", "app/persona"),
        ):
            args.extend(["--add-data", str(root / source) + os.pathsep + target])
        for mod in ("pytest", "IPython", "matplotlib", "torch", "torchvision", "scipy", "PySide6",
                    "PyQt5", "transformers", "pandas", "uvloop", "yt_dlp"):
            args.extend(["--exclude-module", mod])
        args.append(str(root / "clients/windows/launcher.py"))
        env = {**os.environ, "PYTHONPATH": deps, "PYINSTALLER_CONFIG_DIR": str(work / "pyi-cache")}
        subprocess.run(args, check=True, cwd=root, env=env)


if __name__ == "__main__":
    build(Path(__file__).resolve().parents[2])
