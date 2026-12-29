"""启动器在全部后台任务退出后执行恢复，自动回滚失败时停止重启。"""
from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path

from app.config import Settings
from app.memory.backup import BackupManager, RestoreRollbackError
from app.memory.db import Database
from app.memory.profile import ProfileStore
from app.memory.state import StateStore
from app.memory.store import MemoryStore


def restore_stopped(settings: Settings, path: Path, *, expected_bundle: str | None = None) -> dict[str, object]:
    db = Database(settings.db_path)
    manager = BackupManager(db=db, store=MemoryStore(db), profile=ProfileStore(db), state=StateStore(db),
                            backups_dir=settings.backups_dir, data_dir=settings.data_dir)
    try:
        safety = manager.restore(path, merge_inputs=True, expected_bundle=expected_bundle)
        result = {"ok": True, "backup": path.name, "safetyBackup": safety.name,
                  "message": "已完成恢复；恢复前数据已另存完整备份", "at": datetime.now().astimezone().isoformat()}
    except RestoreRollbackError as exc:
        result = {"ok": False, "backup": path.name, "message": str(exc), "safetyBackup": exc.safety_name,
                  "requiresManualRecovery": True, "at": datetime.now().astimezone().isoformat()}
    except Exception as exc:
        result = {"ok": False, "backup": path.name, "message": f"恢复未完成，请核对当前库和安全备份。{exc}",
                  "at": datetime.now().astimezone().isoformat()}
    finally:
        db.close()
    staging = settings.data_dir / "restore-result.json.tmp"
    staging.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
    os.replace(staging, settings.data_dir / "restore-result.json")
    return result
