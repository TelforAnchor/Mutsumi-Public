"""在独立临时目录恢复升级前备份，并核对增量建表不会改掉原有资料。"""
from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.memory.archive import verify_raw_archive  # noqa: E402
from app.memory.db import Database  # noqa: E402


def verify(recovery: Path) -> dict:
    manifest = json.loads((recovery / "manifest.json").read_text(encoding="utf-8"))
    for name, digest in manifest["files"].items():
        if hashlib.sha256((recovery / name).read_bytes()).hexdigest() != digest:
            raise ValueError(f"备份校验失败：{name}")
    with tempfile.TemporaryDirectory(prefix="companion-restore-", dir=ROOT / "var") as directory:
        target = Path(directory)
        shutil.copy2(recovery / "mutsumi.db", target / "mutsumi.db")
        with zipfile.ZipFile(recovery / "files.zip") as archive:
            for item in archive.infolist():
                if not (target / item.filename).resolve().is_relative_to(target.resolve()):
                    raise ValueError("备份中存在越界路径")
            archive.extractall(target)
        old = sqlite3.connect(target / "mutsumi.db")
        assert old.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        names = {row[0] for row in old.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        tracked = [name for name in ("messages", "facts", "episodes", "plans", "reminders", "pinned",
                                     "state", "meta", "settings", "claims", "evidence", "candidates", "inbox",
                                     "life_threads", "life_day_plans", "contacts") if name in names]
        before = {name: old.execute(f'SELECT * FROM "{name}" ORDER BY rowid').fetchall() for name in tracked}
        old.close()
        migrated = Database(target / "mutsumi.db")
        try:
            for name, rows in before.items():
                after = [tuple(row) for row in migrated.query(f'SELECT * FROM "{name}" ORDER BY rowid')]
                assert rows == after, f"迁移修改了既有资料：{name}"
            checked = 0
            missing_legacy = 0
            for row in migrated.query("SELECT DISTINCT raw_archive_ref FROM episodes WHERE raw_archive_ref!=''"):
                ref = row[0]
                if not (target / ref).exists():
                    missing_legacy += 1
                    continue
                verify_raw_archive(target, ref)
                checked += 1
            for name in ("companion_tasks", "companion_readings", "companion_runs", "delivery_actions"):
                assert migrated.scalar(f'SELECT COUNT(*) FROM "{name}"') == 0
            assert migrated.scalar("PRAGMA integrity_check") == "ok"
            return {"status": "passed", "unchanged_rows": {name: len(rows) for name, rows in before.items()},
                    "readable_archives": checked, "preexisting_missing_archive_refs": missing_legacy,
                    "note": "仅在备份副本演练，未访问或覆盖生产库；旧代码可忽略新增表。"}
        finally:
            migrated.close()


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    path = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(json.loads(
        (ROOT / "var/companion-agent-recovery.json").read_text(encoding="utf-8"))["path"])
    report = verify(path)
    (ROOT / "var/companion-restore-verification.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False))
