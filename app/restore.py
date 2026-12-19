"""启动器在全部后台任务退出后执行恢复，成功或失败后重新构造应用上下文。"""
from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path

from app.config import Settings
from app.memory.backup import BackupManager
from app.memory.db import Database
from app.memory.profile import ProfileStore
from app.memory.state import StateStore
from app.memory.store import MemoryStore


def restore_stopped(settings: Settings, path: Path) -> dict[str, object]:
    db = Database(settings.db_path)
    # 恢复请求之后、正式退出之前收到的输入不能随旧快照一起被抹掉。
    pending = [dict(row) for row in db.query("SELECT * FROM inbox WHERE state IN ('pending','processing','interrupted','failed')")]
    manager = BackupManager(db=db, store=MemoryStore(db), profile=ProfileStore(db), state=StateStore(db),
                            backups_dir=settings.backups_dir, data_dir=settings.data_dir)
    try:
        safety = manager.restore(path)
        for row in pending:
            db.execute(
                "INSERT OR IGNORE INTO inbox(receipt_id,world_id,conversation_id,raw_text,metadata_json,received_at,state)"
                " VALUES(?,?,?,?,?,?,'interrupted')",
                tuple(row[k] for k in ("receipt_id", "world_id", "conversation_id", "raw_text", "metadata_json", "received_at")),
            )
        result = {"ok": True, "backup": path.name, "safetyBackup": safety.name,
                  "message": "已安全恢复并重新启动；恢复前数据已另存完整备份", "at": datetime.now().astimezone().isoformat()}
    except Exception as exc:
        result = {"ok": False, "backup": path.name, "message": f"恢复未完成，已保留原库：{exc}",
                  "at": datetime.now().astimezone().isoformat()}
    finally:
        db.close()
    staging = settings.data_dir / "restore-result.json.tmp"
    staging.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
    os.replace(staging, settings.data_dir / "restore-result.json")
    return result
