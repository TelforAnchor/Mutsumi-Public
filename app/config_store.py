"""配置的持久化。

后台图形界面改过的配置存进数据库的 `settings` 表（键前缀 `config.`），
启动时读出来覆盖 `.env` 的默认值。

为什么要落库而不是写 `.env`：
  · `.env` 是"部署方给的默认值"，用户不该被要求去编辑它；
  · 落库后跟着数据库一起被自动备份，误改也能回滚；
  · 密钥不进版本库、不进日志。

优先级：**数据库覆盖 > 环境变量 / .env > 代码默认值**。
"""

from __future__ import annotations

import json
from typing import Any

from app.config import CONFIG_FIELDS, Settings
from app.core.logging import get_logger
from app.memory.db import Database

log = get_logger("config.store")

PREFIX = "config."


class ConfigStore:
    def __init__(self, db: Database) -> None:
        self.db = db

    # ------------------------------------------------------------------ 读
    def load(self) -> dict[str, Any]:
        """读出所有覆盖项。脏数据一律丢弃，绝不让一条坏配置把启动搞崩。"""
        values: dict[str, Any] = {}
        try:
            rows = self.db.query("SELECT key, value FROM settings WHERE key LIKE ?", (f"{PREFIX}%",))
        except Exception:
            log.warning("读取配置覆盖失败，回退到 .env 默认值", exc_info=True)
            return {}

        for row in rows:
            key = str(row["key"])[len(PREFIX) :]
            if key not in CONFIG_FIELDS:
                continue  # 老版本留下的键，忽略
            try:
                values[key] = json.loads(row["value"])
            except (ValueError, TypeError):
                log.warning("配置项 %s 的值无法解析，已忽略", key)
        return values

    # ------------------------------------------------------------------ 写
    def save(self, values: dict[str, Any]) -> None:
        if not values:
            return
        rows = [
            (f"{PREFIX}{key}", json.dumps(value, ensure_ascii=False), _now())
            for key, value in values.items()
            if key in CONFIG_FIELDS
        ]
        if not rows:
            return
        self.db.execute_many(
            "INSERT INTO settings(key, value, updated_at) VALUES(?,?,?)"
            " ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
            rows,
        )

    def clear(self, keys: list[str] | None = None) -> int:
        """清除覆盖（恢复成 .env 默认值）。keys=None 表示全清。返回清除条数。"""
        if keys is None:
            cursor = self.db.execute("DELETE FROM settings WHERE key LIKE ?", (f"{PREFIX}%",))
            return cursor.rowcount or 0

        existing = [key for key in keys if key in CONFIG_FIELDS]
        if not existing:
            return 0
        # execute_many 不返回 rowcount，所以先数一遍
        placeholders = ",".join("?" * len(existing))
        removed = int(
            self.db.scalar(
                f"SELECT COUNT(*) FROM settings WHERE key IN ({placeholders})",
                [f"{PREFIX}{key}" for key in existing],
                default=0,
            )
        )
        self.db.execute_many(
            "DELETE FROM settings WHERE key = ?", [(f"{PREFIX}{key}",) for key in existing]
        )
        return removed

    # ------------------------------------------------------------------ 辅助
    def overridden_keys(self) -> list[str]:
        return sorted(self.load())

    def apply_to(self, settings: Settings) -> list[str]:
        """把覆盖应用到 Settings 实例上。返回真正生效的键。"""
        values = {key: value for key, value in self.load().items() if not key.startswith("pet_sync_")}
        if not values:
            return []
        applied, rejected = settings.apply_config(values)
        if rejected:
            log.warning("以下配置项被拒绝，使用默认值: %s", rejected)
        if applied:
            log.info("已应用 %d 项后台配置覆盖", len(applied))
        return applied


def _now() -> str:
    from datetime import datetime

    return datetime.now().isoformat(timespec="seconds")
