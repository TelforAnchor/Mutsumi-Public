"""启动引导：在**任何人读配置之前**把数据库里的覆盖应用上去。

为什么需要单独一层：监听端口、连接方式、反向 WS 路径这几项决定「进程怎么起来」
（`scripts/start.py` 用端口、`create_app()` 用连接方式挂路由），而它们都发生在
`build()` 之前。数据库里的覆盖以前只在 `build()` 里应用，于是：

  · GUI 改了端口 → 重启后服务仍监听 `.env` 的端口；
  · GUI 改了连接方式/反连路径 → 路由按 `.env` 挂，OneBot 客户端却按库里的值连；
  · NapCat 页按库里的值生成地址 → 用户照着填，连到一个没人监听的地址。

`build()` 之后还会再应用一次（幂等），所以这里只负责「早」。
"""

from __future__ import annotations

from app.config import Settings, get_settings
from app.core.logging import get_logger

log = get_logger("bootstrap")

__all__ = ["load_runtime_settings"]


def load_runtime_settings(settings: Settings | None = None) -> Settings:
    """读一次数据库覆盖并就地应用到 `settings`。失败就用 `.env` 的值。

    库文件不存在时**不创建**它：全新安装在这里只该用 `.env` 的默认值，
    启动路径不该顺手在别人的机器上写文件。
    """
    settings = settings or get_settings()
    from app.private_owner import verify_binding
    verify_binding(settings)
    try:
        if not settings.db_path.exists():
            return settings

        # 延迟导入：`app.memory.db` 与本模块互相不依赖，但这样能让导入顺序
        # 完全由调用方决定，也避免 app.config ↔ app.config_store 的循环。
        import json
        import sqlite3
        from contextlib import closing
        with closing(sqlite3.connect(settings.db_path.resolve().as_uri()+"?mode=ro",uri=True)) as db:
            rows=db.execute("SELECT key,value FROM settings WHERE key LIKE 'config.%'")
            values={}
            for key,encoded in rows:
                try:
                    values[key.removeprefix("config.")]=json.loads(encoded)
                except (TypeError,ValueError):
                    continue
        applied,_=settings.apply_config(values)
        if applied:
            log.info("启动前已应用 %d 项后台配置覆盖", len(applied))
    except Exception:
        log.warning("读取后台配置覆盖失败，改用 .env / 默认值", exc_info=True)
    return settings
