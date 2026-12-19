"""Build the distributable desktop runtime with the public data allowlist."""
import json
import os
import subprocess
import sys
from pathlib import Path

root=Path(__file__).resolve().parents[2]
work=root/"var/companion-build"
release=work/"release"
release.mkdir(parents=True,exist_ok=True)
staged=work/"public-life"
staged.mkdir(exist_ok=True)
for src in (root/"app/life").glob("*.json"):
    data=json.loads(src.read_text("utf8"))
    if src.name=="life_calendar.json":
        data["10-31"]["occasion"]="万圣节前夜。"
    (staged/src.name).write_text(json.dumps(data,ensure_ascii=False),encoding="utf8")
deps=str(work/"builddeps")
args=[sys.executable,"-m","PyInstaller","--noconfirm","--windowed","--name","MutsumiCompanion","--onedir",
      "--paths",str(root),"--paths",deps,"--distpath",str(release),"--workpath",str(work/"pyi"),
      "--specpath",str(work),"--add-data",str(staged)+os.pathsep+"app/life",
      "--add-data",str(root/"app/memory/schema.sql")+os.pathsep+"app/memory",
      "--add-data",str(root/"app/admin/companion.html")+os.pathsep+"app/admin",
      "--add-data",str(root/"app/admin/picture-editor.html")+os.pathsep+"app/admin",
      "--add-data",str(root/"app/admin/companion_art")+os.pathsep+"app/admin/companion_art",
      "--icon",str(root/"app/admin/companion_art/icons/app.ico"),
      "--add-data",str(root/"app/desktop/companion-stage.html")+os.pathsep+"app/desktop",
      "--add-data",str(root/"app/admin/static")+os.pathsep+"app/admin/static",
      "--add-data",str(root/"app/persona/*.md")+os.pathsep+"app/persona",
      "--add-data",str(root/"app/persona/style_cards.json")+os.pathsep+"app/persona"]
for mod in ["pytest","IPython","matplotlib","torch","torchvision","scipy","PySide6","PyQt5","transformers","pandas","uvloop","yt_dlp"]:
    args+=["--exclude-module",mod]
args+=[str(root/"clients/windows/launcher.py")]
subprocess.run(args,check=True,cwd=root,env={**os.environ,"PYTHONPATH":deps,"PYINSTALLER_CONFIG_DIR":str(work/"pyi-cache")})
