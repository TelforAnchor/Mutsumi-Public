"""Run the local Phase 1 tests from a clean source copy, without project data or .env."""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCES = ("app", "tests", "clients/sync", "clients/android", "clients/windows", "scripts",
           "web/src", "web/scripts", "tools", "native", "assets", "deploy", "docs/plans")
FILES = ("README.md", "pyproject.toml", "requirements.txt", "requirements-dev.txt",
         "requirements-desktop.txt", ".env.example", ".gitignore", ".dockerignore",
         "web/package.json", "web/index.html")
IGNORE = shutil.ignore_patterns("__pycache__", ".gradle", "signing", "recovery", "cloud-backups",
                               "persona-backups", "data", "build", "node_modules", "*.db", "*.jks",
                               "*.keystore", ".env", "*.pem", "*.pfx", "*.key", "*.apk")


def run(tests):
    with tempfile.TemporaryDirectory(prefix="r29-check-") as directory:
        base = Path(directory)
        work = base / "bot" / "Mutsumi"
        work.mkdir(parents=True)
        for name in SOURCES:
            if (ROOT / name).is_dir():
                shutil.copytree(ROOT / name, work / name, ignore=IGNORE)
        for name in FILES:
            if (ROOT / name).is_file():
                shutil.copy(ROOT / name, work / name)
        env = dict(os.environ, PYTHONUTF8="1", MUTSUMI_DATA_DIR=str(work / "data"), PYTHONDONTWRITEBYTECODE="1")
        for binary in ("ffmpeg", "ffprobe"):
            path = ROOT / "data" / "GPT-SoVITS" / "runtime" / f"{binary}.exe"
            if path.is_file():
                env.setdefault("MEDIA_TEST_" + binary.upper(), str(path))
        if env.get("MEDIA_TEST_FFMPEG"):
            env["PATH"] = str(Path(env["MEDIA_TEST_FFMPEG"]).parent) + os.pathsep + env["PATH"]
        result = subprocess.run([sys.executable, "-m", "pytest", "-q", "-rs", "--tb=short",
                                 "--basetemp", str(base / "pytest"), *tests], cwd=work, env=env)
        return result.returncode


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--jobs", type=int, default=1, choices=range(1, 9))
    parser.add_argument("tests", nargs="*")
    args = parser.parse_args()
    tests = args.tests or sorted(path.relative_to(ROOT).as_posix() for path in (ROOT / "tests").glob("test_*.py"))
    with ThreadPoolExecutor(max_workers=args.jobs) as executor:
        codes = list(executor.map(run, [tests[i::args.jobs] for i in range(min(args.jobs, len(tests)))]))
    sys.exit(int(any(codes)))
