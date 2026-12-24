"""SQLite 连接与建表。

只有一个用户、几千条记忆，所以刻意选择：单文件、WAL、单连接、无 ORM。
SQL 直接写，出问题一眼能看懂。
"""

from __future__ import annotations

import contextlib
import sqlite3
import threading
from collections.abc import Iterable, Iterator, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

from app.core.logging import get_logger

log = get_logger("memory.db")

SCHEMA_PATH = Path(__file__).parent / "schema.sql"
# v2：episodes 升级为 memory packet（只加列，见 app/memory/migrate.py）
SCHEMA_VERSION = 2


class Database:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        # 写事务嵌套深度。0 = 没有活动事务；>0 时内层用 SAVEPOINT。
        self._depth = 0
        self._conn = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self._configure()
        self._migrate()
        from app.memory.migrate import ensure_r39_schema, ensure_r40_schema, ensure_r41_feedback_schema

        ensure_r39_schema(self)
        ensure_r40_schema(self)
        ensure_r41_feedback_schema(self)
        with self.write() as conn:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS summary_reviews ("
                "episode_id INTEGER PRIMARY KEY REFERENCES episodes(id) ON DELETE CASCADE,"
                "status TEXT NOT NULL, detail TEXT NOT NULL, created_at TEXT NOT NULL, reverted_at TEXT)"
            )
            conn.execute(
                "CREATE TABLE IF NOT EXISTS summary_clarifications ("
                "source_id INTEGER PRIMARY KEY REFERENCES episodes(id) ON DELETE CASCADE,"
                "target_id INTEGER NOT NULL REFERENCES episodes(id) ON DELETE CASCADE,"
                "prior TEXT NOT NULL, note TEXT NOT NULL, evidence_id INTEGER NOT NULL,"
                "created_at TEXT NOT NULL, reverted_at TEXT)"
            )
            conn.execute(
                "CREATE TABLE IF NOT EXISTS episode_repairs ("
                "episode_id INTEGER PRIMARY KEY REFERENCES episodes(id) ON DELETE CASCADE,"
                "run_id TEXT NOT NULL, previous TEXT NOT NULL, vector BLOB, changed_at TEXT NOT NULL,"
                "effective TEXT, undone INTEGER NOT NULL DEFAULT 0)"
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_summary_target ON summary_clarifications(target_id)")
            if not any(row[1] == "stages_json" for row in conn.execute("PRAGMA table_info(benchmark_logs)")):
                conn.execute("ALTER TABLE benchmark_logs ADD COLUMN stages_json TEXT NOT NULL DEFAULT '{}'")
        from app.life.migrate import ensure_progression_schema
        ensure_progression_schema(self)
        from app.life.plan_lifecycle import ensure_schema as ensure_plan_schema
        ensure_plan_schema(self)

    # ---------------------------------------------------------------- 基础设置
    def _configure(self) -> None:
        with self._lock:
            self._execute_script(SCHEMA_PATH.read_text(encoding="utf-8"))

    def _migrate(self) -> None:
        current = self.get_meta("schema_version")
        if current is None:
            self.set_meta("schema_version", str(SCHEMA_VERSION))
        elif int(current) != SCHEMA_VERSION:
            # 不在这里自动改表：加列/建链要走 scripts/migrate_packets.py（先备份、可回滚）。
            log.warning(
                "记忆库 schema 版本不一致: 库内=%s 代码=%s；请先运行 "
                "scripts/migrate_packets.py --apply",
                current,
                SCHEMA_VERSION,
            )

    def _execute_script(self, script: str) -> None:
        with self._lock:
            self._conn.executescript(script)

    # ------------------------------------------------------------------ 事务
    @contextlib.contextmanager
    def write(self) -> Iterator[sqlite3.Connection]:
        """写事务。**可以嵌套**：外层 BEGIN/COMMIT，内层用 SAVEPOINT。

        为什么必须支持嵌套：这一层的约定就是「一个逻辑操作一个事务」，而逻辑操作
        会互相调用（归纳调用存储、同步调用画像）。原先的实现不管嵌套、每层都发
        `BEGIN`——SQLite 会直接抛 `cannot start a transaction within a transaction`，
        也就是说文档写着"嵌套是安全的"，实际一嵌套就炸，而且炸在最难复现的路径上。

        内层失败只回滚到自己的 SAVEPOINT，外层可以继续（也可能继续往外抛）。
        `self._depth` 只在持有 `self._lock` 时读写，所以不需要额外的锁。
        """
        with self._lock:
            depth = self._depth
            savepoint = f"db_write_{depth}" if depth else ""
            if depth:
                self._conn.execute(f"SAVEPOINT {savepoint}")
            else:
                self._conn.execute("BEGIN")
            self._depth = depth + 1
            try:
                yield self._conn
            except Exception:
                if depth:
                    self._conn.execute(f"ROLLBACK TO {savepoint}")
                    self._conn.execute(f"RELEASE {savepoint}")
                else:
                    self._conn.execute("ROLLBACK")
                raise
            else:
                if depth:
                    self._conn.execute(f"RELEASE {savepoint}")
                else:
                    self._conn.execute("COMMIT")
            finally:
                self._depth = depth

    # ------------------------------------------------------------------ 查询
    def query(self, sql: str, params: Sequence[Any] = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self._conn.execute(sql, params).fetchall()

    def query_one(self, sql: str, params: Sequence[Any] = ()) -> sqlite3.Row | None:
        with self._lock:
            return self._conn.execute(sql, params).fetchone()

    def execute(self, sql: str, params: Sequence[Any] = ()) -> sqlite3.Cursor:
        with self._lock:
            return self._conn.execute(sql, params)

    def execute_many(self, sql: str, rows: Iterable[Sequence[Any]]) -> None:
        rows = list(rows)
        if not rows:
            return
        with self._lock:
            self._conn.executemany(sql, rows)

    def scalar(self, sql: str, params: Sequence[Any] = (), default: Any = None) -> Any:
        row = self.query_one(sql, params)
        if row is None:
            return default
        value = row[0]
        return default if value is None else value

    # ------------------------------------------------------------------ meta
    def get_meta(self, key: str, default: str | None = None) -> str | None:
        row = self.query_one("SELECT value FROM meta WHERE key = ?", (key,))
        return row["value"] if row else default

    def set_meta(self, key: str, value: str) -> None:
        self.execute(
            "INSERT INTO meta(key, value) VALUES(?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )

    def bump_revision(self) -> int:
        """记忆版本号。每写一次自增——镜像导出与双端同步靠它。

        **走 `write()` 而不是自己发 BEGIN**：几乎每个写入方法（`add_fact`、
        `add_episode`、画像更新……）都会调用这里。它要是自己开事务，
        外面任何一次「把几个写操作包成一个事务」都会撞上
        `cannot start a transaction within a transaction` —— 包事务的人反而把功能弄坏。
        """
        with self.write() as conn:
            row = conn.execute("SELECT value FROM meta WHERE key = 'memory_revision'").fetchone()
            revision = int(row["value"]) + 1 if row else 1
            conn.execute(
                "INSERT INTO meta(key, value) VALUES('memory_revision', ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (str(revision),),
            )
        return revision

    def revision(self) -> int:
        return int(self.get_meta("memory_revision", "0") or 0)

    # ------------------------------------------------------------------ 备份
    def backup_to(self, target: Path) -> Path:
        """用 SQLite 官方在线备份 API——比拷文件安全得多（WAL 下尤其）。"""
        target.parent.mkdir(parents=True, exist_ok=True)
        # Use a dedicated read connection so copying a large WAL database never
        # holds the conversation connection's Python lock for the whole copy.
        with contextlib.closing(sqlite3.connect(target)) as dest:
            if str(self.path) == ":memory:":
                with self._lock:
                    self._conn.backup(dest)
            else:
                uri = self.path.resolve().as_uri() + "?mode=ro"
                with contextlib.closing(sqlite3.connect(uri, uri=True)) as source:
                    source.backup(dest, pages=512)
        return target

    # ------------------------------------------------------------------ 维护
    def stats(self) -> dict[str, int]:
        tables = ("messages", "episodes", "facts", "claims", "evidence", "candidates", "pinned", "proactive_log")
        out: dict[str, int] = {}
        for table in tables:
            out[table] = int(self.scalar(f"SELECT COUNT(*) FROM {table}", default=0))
        out["revision"] = self.revision()
        try:
            out["sizeBytes"] = self.path.stat().st_size
        except OSError:
            out["sizeBytes"] = 0
        return out

    def vacuum(self) -> None:
        with self._lock:
            self._conn.execute("VACUUM")

    def close(self) -> None:
        """关闭连接。**幂等且不抛异常**。

        停机路径上必须绝对安静：桌宠同步可能还在 worker 线程里写库，
        这时 close 会报 "Cannot operate on a closed database" / "database is locked"。
        如果它把 `AppContext.stop()` 打断，后面的 `set_active(None)` 就不会执行，
        进程会留在"半启动"状态。关闭失败最多是数据没来得及 checkpoint，
        比起停机流程被炸断，这个代价小得多。
        """
        with self._lock:
            with contextlib.suppress(sqlite3.Error):
                self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            with contextlib.suppress(sqlite3.Error):
                self._conn.close()

    def reopen(self) -> None:
        """重新打开同一个库文件（备份恢复之后必须做）。

        `close()` 之后连接就是死的。恢复备份会把库文件整个换掉，如果不重建连接，
        进程里每一个查询都会报 `Cannot operate on a closed database`——
        而接口还在告诉用户「已恢复，重启后生效」。恢复是覆盖数据的高危操作，
        不能让它顺手把正在跑的进程弄成半死状态。
        """
        with self._lock:
            with contextlib.suppress(sqlite3.Error):
                self._conn.close()
            self._depth = 0
            self._conn = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
            self._conn.row_factory = sqlite3.Row
            self._configure()

    # ------------------------------------------------------------------ 时间
    @staticmethod
    def stamp() -> tuple[str, float]:
        now = datetime.now()
        return now.isoformat(timespec="seconds"), now.timestamp()
