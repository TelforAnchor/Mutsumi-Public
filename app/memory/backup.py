"""备份与镜像导出。

两件事，用途不同：

  · **数据库备份**（.db.gz）——为了「万一」：损坏、误删、升级失败。
    用 SQLite 官方在线备份 API，WAL 模式下也安全。

  · **JSON 镜像**（mirror.json + mirror-manifest.json）——为了「搬家和联动」。
    人类可读、带 revision 与 sha256，格式对齐桌宠 2.0 的 mirror-manifest，
    将来与桌宠双端同步时直接复用同一套版本协议。

保留策略由 KEEP_RECENT、KEEP_DAILY_DAYS 和 KEEP_WEEKLY_DAYS 控制。
"""

from __future__ import annotations

import contextlib
import gzip
import hashlib
import json
import os
import shutil
import tempfile
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from app.core.logging import get_logger, perspective
from app.memory.db import Database
from app.memory.profile import ProfileStore
from app.memory.recovery import bundle_status, copy_atomically, save_files, stage_files, validate_database
from app.memory.state import StateStore
from app.memory.store import MemoryStore

log = get_logger("memory.backup")

def snapshot_bytes(source: Path, *, bundle: bool = False) -> int:
    # Keep space for the running database and WAL even when backup rotation stalls.
    size = source.stat().st_size
    wal = Path(str(source) + "-wal")
    with contextlib.suppress(FileNotFoundError):
        size += wal.stat().st_size
    required = size * (2 if bundle else 1) + 512 * 1024**2
    if bundle:
        from app.memory.recovery import FILE_DIRS, FILE_NAMES
        extras = [source.parent / name for name in FILE_NAMES]
        for name in FILE_DIRS:
            extras.extend((source.parent / name).rglob("*"))
        required += sum(p.stat().st_size for p in extras if p.is_file())
    return required


def reserve_snapshot_space(source: Path, directory: Path, *, bundle: bool = False) -> None:
    required = snapshot_bytes(source, bundle=bundle)
    if shutil.disk_usage(directory).free < required:
        raise OSError("可用空间不足以安全生成快照，保留已有备份并暂停本次导出")


MIRROR_SCHEMA_VERSION = 1
KEEP_RECENT = 3
KEEP_DAILY_DAYS = 0
KEEP_WEEKLY_DAYS = 0


@dataclass
class BackupEntry:
    path: str
    name: str
    sizeBytes: int
    createdAt: str
    kind: str  # db / mirror
    completeBundle: bool = False
    bundleStatus: str = "database_only"


class RestoreRollbackError(RuntimeError):
    """The launcher must stop until the operator verifies the live files."""

    def __init__(self, safety: Path | None):
        self.safety_name = safety.name if safety else None
        super().__init__(f"自动回滚失败，已停止自动重启，请核对当前库和配套文件。安全快照 {self.safety_name or '未创建'}")


class BackupManager:
    def __init__(
        self,
        *,
        db: Database,
        store: MemoryStore,
        profile: ProfileStore,
        state: StateStore,
        backups_dir: Path,
        data_dir: Path,
    ) -> None:
        self.db = db
        self.store = store
        self.profile = profile
        self.state = state
        self.backups_dir = Path(backups_dir)
        self.data_dir = Path(data_dir)
        self.backups_dir.mkdir(parents=True, exist_ok=True)

    # ================================================================== 数据库
    def backup(self, *, reason: str = "scheduled", compress: bool = True) -> Path:
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        base = self.backups_dir / f"mutsumi-{stamp}-{reason}.db"
        target = base.with_suffix(".db.gz") if compress else base
        raw = Path(str(base) + ".tmp")
        pending = Path(str(target) + ".pending")
        try:
            reserve_snapshot_space(Path(self.db.path), self.backups_dir, bundle=True)
            self.db.backup_to(raw)
            validate_database(raw)
            if compress:
                with raw.open("rb") as src, gzip.open(pending, "wb", compresslevel=6) as dst:
                    shutil.copyfileobj(src, dst, length=1 << 20)
            else:
                os.replace(raw, pending)
            save_files(self.data_dir, pending)
            # 配套文件先到位，最后发布数据库；界面不会看到半份新备份。
            for suffix in (".files.zip", ".manifest.json"):
                os.replace(Path(str(pending) + suffix), Path(str(target) + suffix))
            os.replace(pending, target)
        finally:
            for path in (raw, pending, Path(str(pending) + ".files.zip"),
                         Path(str(pending) + ".manifest.json")):
                path.unlink(missing_ok=True)
            if not target.exists():
                for suffix in (".files.zip", ".manifest.json"):
                    Path(str(target) + suffix).unlink(missing_ok=True)
        if reason != "pre-restore":  # Keep the selected snapshot throughout recovery.
            self.prune()
        log.info("备份完成: %s (%.1f KB)", target.name, target.stat().st_size / 1024)
        return target

    def list_backups(self) -> list[BackupEntry]:
        entries: list[BackupEntry] = []
        for path in sorted(self.backups_dir.glob("mutsumi-*"), reverse=True):
            if not path.is_file():
                continue
            if (path.name.endswith((".manifest.json",))
                    or not path.name.endswith((".db.gz", ".db", ".json"))):
                continue
            stat = path.stat()
            bundle = "mirror" if path.name.endswith(".json") else bundle_status(path)
            entries.append(
                BackupEntry(
                    path=str(path),
                    name=path.name,
                    sizeBytes=stat.st_size + sum(p.stat().st_size for p in (Path(str(path) + ".files.zip"), Path(str(path) + ".manifest.json")) if p.exists()),
                    createdAt=datetime.fromtimestamp(stat.st_mtime).isoformat(timespec="seconds"),
                    kind="mirror" if path.name.endswith(".json") else "db",
                    completeBundle=bundle == "complete", bundleStatus=bundle,
                )
            )
        return entries

    def prune(self) -> int:
        """按保留策略清理。返回删除数量。

        `.db.gz` 走「最近 N 份 + 每日/每周各留一份」；`.json` 镜像每份约 700KB
        且从不会被恢复，按天保留同一套口径、但条数上限更紧——否则备份目录会
        被一堆镜像撑爆，而它们只是给人看的快照。
        """
        candidates = [
            path
            for path in self.backups_dir.glob("mutsumi-*.db.gz")
            if path.is_file()
        ]
        candidates.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        now = datetime.now()

        keep: set[Path] = set()
        seen_days: set[str] = set()
        seen_weeks: set[str] = set()
        targets: list[Path] = []
        if len(candidates) > KEEP_RECENT:
            keep.update(candidates[:KEEP_RECENT])
            for path in candidates[KEEP_RECENT:]:
                created = datetime.fromtimestamp(path.stat().st_mtime)
                age = now - created
                day_key = created.strftime("%Y-%m-%d")
                week_key = created.strftime("%G-W%V")

                if age <= timedelta(days=KEEP_DAILY_DAYS) and day_key not in seen_days:
                    keep.add(path)
                    seen_days.add(day_key)
                elif age <= timedelta(days=KEEP_WEEKLY_DAYS) and week_key not in seen_weeks:
                    keep.add(path)
                    seen_weeks.add(week_key)
            targets.extend(candidates)

        # 镜像与 manifest 一起按最新 KEEP_RECENT 份滚动保留，免得留下孤儿 manifest 或无限堆积
        mirrors = sorted(
            (
                path for path in self.backups_dir.glob("mutsumi-mirror-*.json")
                if path.is_file() and not path.name.startswith("mutsumi-mirror-manifest-")
            ),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        keep_mirrors = set(mirrors[:KEEP_RECENT])
        keep.update(keep_mirrors)
        for m in keep_mirrors:
            manifest = self.backups_dir / m.name.replace("mutsumi-mirror-", "mutsumi-mirror-manifest-", 1)
            if manifest.is_file():
                keep.add(manifest)
        targets.extend(path for path in self.backups_dir.glob("mutsumi-mirror-*.json") if path.is_file())
        # 去重。
        targets = list(dict.fromkeys(targets))

        removed = 0
        for path in targets:
            if path in keep:
                continue
            try:
                path.unlink()
                Path(str(path) + ".files.zip").unlink(missing_ok=True)
                Path(str(path) + ".manifest.json").unlink(missing_ok=True)
                removed += 1
            except OSError:
                log.debug("删除旧备份失败: %s", path, exc_info=True)
        return removed

    def restore(self, backup_path: Path, *, safety_backup: bool = True, merge_inputs: bool = False,
                expected_bundle: str | None = None) -> Path:
        """从备份恢复。恢复前先给当前库留一份，避免"恢复错了就没了"。

        **先校验再动手**：备份目录里除了 `.db.gz` 还有人类可读的 `.json` 镜像，
        两者在界面上并排显示。早先这里不校验内容，直接按路径拷过去 ——
        拿镜像恢复会把 live DB 覆盖成一段 JSON，连接当场失效、数据就只能靠
        手工找回。所以现在先解到临时文件，确认是 SQLite 文件再替换。
        """
        backup_path = Path(backup_path)
        if not backup_path.exists():
            raise FileNotFoundError(backup_path)

        if expected_bundle is not None and bundle_status(backup_path) != expected_bundle:
            raise ValueError("备份配套文件已变化，请重新确认恢复范围")
        with tempfile.TemporaryDirectory(prefix="restore-", dir=self.db.path.parent) as temp:
            return self._restore_staged(backup_path, Path(temp), safety_backup, merge_inputs, expected_bundle)

    def _restore_staged(self, backup_path: Path, work: Path, safety_backup: bool, merge_inputs: bool,
                        expected_bundle: str | None) -> Path:
        live = self.db.path
        staging = work / (live.name + ".restore")
        if backup_path.suffix == ".gz":
            with gzip.open(backup_path, "rb") as src, staging.open("wb") as dst:
                shutil.copyfileobj(src, dst, length=1 << 20)
        else:
            shutil.copy2(backup_path, staging)
        with staging.open("rb") as handle:
            header = handle.read(16)
        if header != b"SQLite format 3\x00":
            raise ValueError(f"不是有效的数据库备份：{backup_path.name}")
        self._validate_restore(staging)
        if merge_inputs:
            from app.memory.restore_inputs import preserve_inputs

            preserve_inputs(self.db, staging)
            self._validate_restore(staging)

        moves = stage_files(self.data_dir, backup_path, work / "new", expected_bundle=expected_bundle)
        safety = self.backup(reason="pre-restore") if safety_backup else None
        rollback = work / "rollback.db"
        self.db.backup_to(rollback)
        undo = []
        for index, (_, target) in enumerate(moves):
            saved = work / f"old-{index}"
            if target.exists():
                shutil.copy2(target, saved)
            undo.append((saved, target))
        self.db.close()
        try:
            for source, target in moves:
                copy_atomically(source, target)
            os.replace(staging, live)
            for suffix in ("-wal", "-shm"):
                Path(str(live) + suffix).unlink(missing_ok=True)
            self.db.reopen()
        except Exception:
            self.db.close()
            errors = []
            try:
                copy_atomically(rollback, live)
                for suffix in ("-wal", "-shm"):
                    Path(str(live) + suffix).unlink(missing_ok=True)
                self.db.reopen()
            except Exception as exc:
                errors.append(exc)
            for saved, target in undo:
                try:
                    if saved.exists():
                        copy_atomically(saved, target)
                    else:
                        target.unlink(missing_ok=True)
                except Exception as exc:
                    errors.append(exc)
            if errors:
                raise RestoreRollbackError(safety) from errors[0]
            raise

        log.warning("已从 %s 恢复。安全备份: %s。", backup_path.name, safety)
        return safety or live

    def _validate_restore(self, staged: Path) -> None:
        from app.private_owner import binding, verify_database
        validate_database(staged)
        verify_database(staged, binding(self.data_dir))

    def check_restore(self, backup_path: Path) -> dict[str, object]:
        """在线仅验证；真正替换必须等服务和所有任务退出。"""
        with tempfile.TemporaryDirectory(prefix="check-restore-", dir=self.data_dir) as temp:
            stage = Path(temp)
            with gzip.open(backup_path, "rb") as source, (stage / "snapshot.db").open("wb") as target:
                shutil.copyfileobj(source, target)
            self._validate_restore(stage / "snapshot.db")
            scope = bundle_status(backup_path)
            files = stage_files(self.data_dir, backup_path, stage / "files", expected_bundle=scope)
            return {"files": len(files), "includesColdArchive": scope == "complete"}

    # ================================================================== 镜像
    def export_mirror(self, *, name: str = "mutsumi-mirror") -> tuple[Path, Path]:
        """导出人类可读的 JSON 镜像 + manifest。返回 (mirror, manifest)。"""
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        mirror_path = self.backups_dir / f"{name}-{stamp}.json"
        manifest_path = self.backups_dir / f"{name}-manifest-{stamp}.json"

        payload = self.build_mirror_payload()
        # Avoid holding two additional serialized copies alongside the JSON payload.
        pending = mirror_path.with_suffix(".json.pending")
        try:
            with pending.open("w", encoding="utf-8", newline="\n") as output:
                json.dump(payload, output, ensure_ascii=False, indent=2)
            with pending.open("rb") as source:
                digest = hashlib.file_digest(source, "sha256").hexdigest().upper()
            pending.replace(mirror_path)
        finally:
            pending.unlink(missing_ok=True)

        manifest = {
            "schemaVersion": MIRROR_SCHEMA_VERSION,
            "revision": payload["revision"],
            "exportedUtc": payload["exportedUtc"],
            "mirrorSha256": digest,
            "mirrorBytes": mirror_path.stat().st_size,
            "memoryWeight": payload["stats"]["memoryWeight"],
            "counts": payload["stats"],
            "source": "mutsumi-qq",
        }
        manifest_path.write_text(
            json.dumps(manifest, ensure_ascii=False, indent=4), encoding="utf-8"
        )

        perspective().record(
            "导出镜像",
            body=f"文件: {mirror_path.name}\nrevision: {payload['revision']}\nsha256: {digest[:16]}…",
        )
        log.info("镜像已导出: %s (revision %s)", mirror_path.name, payload["revision"])
        return mirror_path, manifest_path

    def _known_worlds(self) -> list[str]:
        """库里登记过的所有记忆分区（含当前分区）。

        镜像只导一个分区时，线上会导出一个**空**的 `default` 分区（真实数据都在
        `private_<QQ>` 这类分区里），而 manifest、日志、接口全显示成功——
        等真要用这份镜像时才发现里面什么都没有。
        """
        rows = self.db.query("SELECT world_id FROM worlds ORDER BY world_id")
        ids = [str(row["world_id"]) for row in rows]
        if self.store.world_id not in ids:
            ids.insert(0, self.store.world_id)
        return ids

    def _world_snapshot(self, world: str) -> tuple[dict[str, object], dict[str, int]]:
        """摊平一个分区的长期层。返回 (镜像条目, 计数)。"""
        store = MemoryStore(self.db, world)

        facts = [
            {
                "id": row["id"],
                "text": row["text"],
                "importance": float(row["importance"]),
                "tags": _json_list(row["tags_json"]),
                "createdAt": row["created_at"],
                "hitCount": int(row["hit_count"]),
                "pinned": bool(row["pinned"]),
                "archived": bool(row["archived"]),
            }
            for row in store.db.query(
                "SELECT id,text,importance,tags_json,created_at,hit_count,pinned,archived FROM facts WHERE world_id = ? ORDER BY id", (world,)
            )
        ]

        episodes = [
            {
                "id": row["id"],
                "day": row["day"],
                "timeOfDay": row["time_of_day"],
                "title": row["title"],
                "summary": row["summary"],
                "userState": row["user_state"],
                "mutsumiState": row["mutsumi_state"],
                "emotion": row["emotion"],
                "importance": float(row["importance"]),
                "tags": _json_list(row["tags_json"]),
                "createdAt": row["created_at"],
            }
            for row in store.db.query(
                "SELECT id,day,time_of_day,title,summary,user_state,mutsumi_state,emotion,importance,tags_json,created_at FROM episodes WHERE world_id = ? ORDER BY id", (world,)
            )
        ]

        claims = [
            {
                "claimId": row["claim_id"],
                "category": row["category"],
                "slotKey": row["slot_key"],
                "text": row["text"],
                "personaScope": row["persona_scope"],
                "status": row["status"],
                "supportScore": int(row["support_score"]),
                "disputeScore": int(row["dispute_score"]),
                "firstSeen": row["first_seen"],
                "lastSeen": row["last_seen"],
                "confirmedReason": row["confirmed_reason"],
                "supersededBy": row["superseded_by"],
                "pinned": bool(row["pinned"]),
            }
            for row in store.db.query("SELECT * FROM claims WHERE world_id = ? ORDER BY id", (world,))
        ]

        evidence = [
            {
                "evidenceId": row["evidence_id"],
                "claimId": row["claim_id"],
                "category": row["category"],
                "slotKey": row["slot_key"],
                "value": row["value"],
                "evidenceKind": row["evidence_kind"],
                "evidenceQuote": row["evidence_quote"],
                "batchId": row["batch_id"],
                "occurredAt": row["occurred_at"],
            }
            for row in store.db.query("SELECT * FROM evidence WHERE world_id = ? ORDER BY id", (world,))
        ]

        candidates = [
            {
                "category": row["category"],
                "slotKey": row["slot_key"],
                "text": row["text"],
                "status": row["status"],
                "reinforcement": int(row["reinforcement"]),
                "firstSeen": row["first_seen"],
                "lastSeen": row["last_seen"],
                "source": row["source"],
            }
            for row in store.db.query("SELECT * FROM candidates WHERE world_id = ? ORDER BY id", (world,))
        ]

        state = StateStore(self.db, world).get().to_dict()
        counts = {
            "facts": len(facts),
            "episodes": len(episodes),
            "claims": len(claims),
            "evidence": len(evidence),
            "candidates": len(candidates),
            "memoryWeight": len(facts) + len(episodes) * 3 + len(claims) * 2,
        }
        entry = {
            "worldId": world,
            "state": state,
            "pinned": store.pinned(),
            "claims": claims,
            "evidence": evidence,
            "candidates": candidates,
            "facts": facts,
            "episodes": episodes,
        }
        return entry, counts

    def build_mirror_payload(self, worlds: list[str] | None = None) -> dict[str, object]:
        """把库里的东西摊平成一份可读快照（默认覆盖所有分区）。"""
        targets = worlds or self._known_worlds()
        entries: list[dict[str, object]] = []
        totals = {
            "facts": 0,
            "episodes": 0,
            "claims": 0,
            "evidence": 0,
            "candidates": 0,
            "memoryWeight": 0,
        }
        for world in targets:
            entry, counts = self._world_snapshot(world)
            entries.append(entry)
            for key, value in counts.items():
                totals[key] += value

        return {
            "schemaVersion": MIRROR_SCHEMA_VERSION,
            "revision": self.db.revision(),
            "exportedUtc": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
            "worlds": entries,
            "stats": totals,
        }

    # ================================================================== 概览
    def overview(self) -> dict[str, object]:
        entries = self.list_backups()
        try:
            last_restore = json.loads((self.data_dir / "restore-result.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            last_restore = None
        return {
            "lastRestore": last_restore,
            "directory": str(self.backups_dir),
            "count": len(entries),
            "totalBytes": sum(entry.sizeBytes for entry in entries),
            "latest": entries[0].__dict__ if entries else None,
            "entries": [entry.__dict__ for entry in entries[:50]],
            "policy": {
                "keepRecent": KEEP_RECENT,
                "keepDailyDays": KEEP_DAILY_DAYS,
                "keepWeeklyDays": KEEP_WEEKLY_DAYS,
            },
        }


def _json_list(raw: str | None) -> list[str]:
    try:
        value = json.loads(raw or "[]")
    except ValueError:
        return []
    return [str(item) for item in value] if isinstance(value, list) else []
