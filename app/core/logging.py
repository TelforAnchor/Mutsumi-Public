"""日志：标准结构化日志 + 「数据透视日志」。

数据透视日志的做法照搬桌宠 2.0：把人能读懂的、带分隔符的诊断块追加到
一个纯文本文件里，出问题时直接翻文件就能看到「这一轮到底发生了什么」。
同时保留一个内存环形缓冲，供后台 GUI 展示最近 N 条。
"""

from __future__ import annotations

import logging
import logging.handlers
import sys
import threading
from collections import deque
from datetime import datetime
from pathlib import Path
from typing import Any

_LOGGER_NAME = "mutsumi"
_perspective: PerspectiveLog | None = None

_CONSOLE_FORMAT = "%(asctime)s %(levelname)-7s %(name)-22s %(message)s"
_FILE_FORMAT = "%(asctime)s %(levelname)-7s %(name)s:%(lineno)d %(message)s"


def setup_logging(*, level: str = "INFO", log_dir: Path | None = None, filename: str = "mutsumi.log") -> None:
    """配置根 logger。幂等：重复调用会先清空已有 handler。"""
    root = logging.getLogger()
    root.setLevel(level.upper())

    for handler in list(root.handlers):
        root.removeHandler(handler)
        handler.close()

    console = logging.StreamHandler(sys.stdout)
    console.setFormatter(logging.Formatter(_CONSOLE_FORMAT, datefmt="%H:%M:%S"))
    root.addHandler(console)

    if log_dir is not None:
        log_dir.mkdir(parents=True, exist_ok=True)
        file_handler = logging.handlers.RotatingFileHandler(
            log_dir / filename,
            maxBytes=8 * 1024 * 1024,
            backupCount=5,
            encoding="utf-8",
        )
        file_handler.setFormatter(logging.Formatter(_FILE_FORMAT, datefmt="%Y-%m-%d %H:%M:%S"))
        root.addHandler(file_handler)

    # 第三方库降噪（本项目不用 APScheduler，定时任务是自己写的 scheduler.py）
    for noisy in ("httpx", "httpcore", "websockets", "uvicorn.access"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(f"{_LOGGER_NAME}.{name}")


class PerspectiveLog:
    """分块的人类可读诊断日志（照搬桌宠的「数据透视日志」）。"""

    def __init__(self, path: Path, *, keep_days: int = 14, buffer_size: int = 400) -> None:
        self.path = path
        self.keep_days = keep_days
        self._buffer: deque[dict[str, Any]] = deque(maxlen=buffer_size)
        self._lock = threading.Lock()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # 运行期按天滚动用：只在日期变化时检查一次，避免每次 record 都 stat + glob
        self._day = datetime.now().date()

    # ------------------------------------------------------------------ write
    def record(self, section: str, body: str = "", **fields: Any) -> None:
        """写一个诊断块。

        section 是中文标题，例如「上下文拼装」「记忆检索」。
        fields 会以 `key: value` 的形式追加在 body 之后。
        """
        now = datetime.now()
        # 跨天了就**先滚再写**。以前只在启动时调一次 rotate_if_needed，
        # bot 连着跑几天这个文件就一路长下去；而且顺序必须是先滚后写——
        # 先写会把 mtime 变成今天，滚动条件（mtime 早于今天）就永远不成立了。
        today = now.date()
        if today != self._day:
            self._day = today
            self.rotate_if_needed()

        lines = [f"\n================ 【{section}】 [{now:%Y-%m-%d %H:%M:%S}] ================"]
        if body:
            lines.append(body.rstrip("\n"))
        for key, value in fields.items():
            lines.append(f"{key}: {value}")
        chunk = "\n".join(lines) + "\n"

        with self._lock:
            try:
                with self.path.open("a", encoding="utf-8") as fh:
                    fh.write(chunk)
            except OSError:
                # 日志失败绝不能拖垮主流程
                get_logger("perspective").warning("写入数据透视日志失败", exc_info=True)
            self._buffer.append(
                {
                    "ts": now.isoformat(timespec="seconds"),
                    "section": section,
                    "body": body,
                    "fields": {k: str(v) for k, v in fields.items()},
                }
            )

    # ------------------------------------------------------------------- read
    def recent(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            items = list(self._buffer)
        return items[-limit:][::-1]

    def clear_buffer(self) -> None:
        with self._lock:
            self._buffer.clear()

    def rotate_if_needed(self) -> None:
        """按天滚动：把旧文件重命名为 .YYYY-MM-DD，并清理超期文件。"""
        if not self.path.exists():
            return
        mtime = datetime.fromtimestamp(self.path.stat().st_mtime)
        today = datetime.now().date()
        with self._lock:
            if mtime.date() < today:
                target = self.path.with_suffix(f".{mtime:%Y-%m-%d}.txt")
                try:
                    if not target.exists():
                        self.path.rename(target)
                except OSError:
                    pass
        cutoff = datetime.now().timestamp() - self.keep_days * 86400
        for old in self.path.parent.glob(f"{self.path.stem}.*.txt"):
            try:
                if old.stat().st_mtime < cutoff:
                    old.unlink()
            except OSError:
                pass


def init_perspective_log(log_dir: Path, *, keep_days: int = 14, filename: str = "小睦_数据透视日志.txt") -> PerspectiveLog:
    global _perspective
    _perspective = PerspectiveLog(log_dir / filename, keep_days=keep_days)
    _perspective.rotate_if_needed()
    return _perspective


def perspective() -> PerspectiveLog:
    """获取数据透视日志。未初始化时退化为写入临时目录，保证调用方不用判空。"""
    global _perspective
    if _perspective is None:
        import tempfile

        _perspective = PerspectiveLog(Path(tempfile.gettempdir()) / "mutsumi_perspective.txt")
    return _perspective
