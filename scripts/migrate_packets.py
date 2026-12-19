r"""把 `episodes` 升级成 memory packet（加列 + 补 key + 建链）。

用法（迁移当天先停 bot）：

```powershell
# 1) 演练：只读，看看会动多少行
.\.venv\Scripts\python.exe scripts\migrate_packets.py --dry-run

# 2) 正式迁移：自动备份 → 加列 → 回填 → 建链 → 校验
.\.venv\Scripts\python.exe scripts\migrate_packets.py --apply

# 3) 单独校验（可拿迁移前的 manifest 逐条比对）
.\.venv\Scripts\python.exe scripts\migrate_packets.py --verify --manifest data\backups\xxx.json

# 4) 回滚（bot 必须停着）
.\.venv\Scripts\python.exe scripts\migrate_packets.py --rollback data\backups\mutsumi-xxx-pre-migration.db.gz
```
"""

from __future__ import annotations

import argparse
import json
import socket
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.memory.db import Database  # noqa: E402
from app.memory.migrate import (  # noqa: E402
    apply_migration,
    backup_database,
    restore_database,
    snapshot,
    verify_migration,
)


def _bot_running(port: int = 8080) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.4)
        return sock.connect_ex(("127.0.0.1", port)) == 0


def _print_verify(report) -> bool:  # type: ignore[no-untyped-def]
    for check in report.checks:
        mark = "OK  " if check.ok else "FAIL"
        print(f"  [{mark}] {check.name}  {check.detail}")
    print("  =>", report.summary_line())
    return report.ok


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="记忆包迁移（episodes → memory packets）")
    parser.add_argument("--db", default=str(ROOT / "data" / "mutsumi.db"), help="数据库路径")
    parser.add_argument("--backup-dir", default=str(ROOT / "data" / "backups"))
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--dry-run", action="store_true", help="只演练，不改库")
    action.add_argument("--apply", action="store_true", help="执行迁移")
    action.add_argument("--verify", action="store_true", help="只校验")
    action.add_argument("--rollback", metavar="BACKUP", help="从 .db.gz 备份恢复")
    parser.add_argument("--manifest", help="迁移前 manifest（verify 时逐条比对）")
    parser.add_argument("--force", action="store_true", help="bot 在跑也强行迁移（不推荐）")
    args = parser.parse_args(argv)

    db_path = Path(args.db)
    if not db_path.exists():
        print(f"数据库不存在: {db_path}")
        return 2

    if args.rollback:
        if _bot_running() and not args.force:
            print("检测到 bot 正在运行（8080 可连）。回滚前请先停掉它，或加 --force。")
            return 3
        restore_database(db_path, Path(args.rollback))
        print(f"已恢复: {db_path}")
        return 0

    if args.apply and _bot_running() and not args.force:
        print("检测到 bot 正在运行（8080 可连）。迁移前请先停掉它，或加 --force。")
        return 3

    db = Database(db_path)
    try:
        if args.dry_run:
            report = apply_migration(db, dry_run=True)
            print(report.summary_line())
            print("（演练模式：数据库未改动）")
            return 0

        if args.verify:
            expected = None
            if args.manifest:
                expected = json.loads(Path(args.manifest).read_text(encoding="utf-8"))
            ok = _print_verify(verify_migration(db, expected=expected))
            return 0 if ok else 1

        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        backups = Path(args.backup_dir)
        before = snapshot(db)
        manifest_path = backups / f"mutsumi-{stamp}-pre-migration-manifest.json"
        manifest_path.parent.mkdir(parents=True, exist_ok=True)
        manifest_path.write_text(json.dumps(before, ensure_ascii=False, indent=2), encoding="utf-8")
        backup_path = backup_database(db, backups / f"mutsumi-{stamp}-pre-migration.db.gz")
        print(f"备份: {backup_path}")
        print(f"快照: {manifest_path}")

        report = apply_migration(db)
        print(report.summary_line())

        ok = _print_verify(verify_migration(db, expected=before))
        if not ok:
            print("\n校验未通过。数据库可用下面这条命令回滚：")
            print(f"  python scripts\\migrate_packets.py --rollback \"{backup_path}\"")
            return 1
        print("\n迁移完成，校验通过。")
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
