"""数据库快照配套文件：可校验、可恢复的冷库与用户素材，不包含模型缓存。"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import zipfile
from contextlib import closing
from itertools import chain
from pathlib import Path
from typing import Any

FILE_DIRS = {"archives", "stickers"}
FILE_NAMES = {"routine_schedule.json", "tts_ref_prompts.json", "send-budget.json", "usage.json", "desktop_pet.json"}


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def validate_database(path: Path) -> None:
    try:
        # 这里只读取已经完成的快照。immutable 避免在 Windows 创建/锁住 WAL 辅助文件。
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)) as conn:
            if conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise ValueError("备份数据库完整性校验未通过")
            if conn.execute("PRAGMA foreign_key_check").fetchone() is not None:
                raise ValueError("备份数据库关联校验未通过")
            tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if not {"meta", "messages", "episodes", "facts"} <= tables:
                raise ValueError("备份缺少必要的记忆表")
    except sqlite3.DatabaseError as exc:
        raise ValueError("备份不是完整可读的 SQLite 数据库") from exc


def save_files(data_dir: Path, backup: Path) -> None:
    root = data_dir.resolve()
    target = Path(str(backup) + ".files.zip")
    temporary = Path(str(target) + ".tmp")
    files: dict[str, str] = {}
    try:
        with zipfile.ZipFile(temporary, "x", zipfile.ZIP_DEFLATED) as archive:
            candidates = chain.from_iterable((root / directory).rglob("*") for directory in sorted(FILE_DIRS))
            for path in chain(candidates, (root / name for name in sorted(FILE_NAMES))):
                rel = path.relative_to(root)
                if not path.is_file() or (rel.parts[0] not in FILE_DIRS and rel.as_posix() not in FILE_NAMES):
                    continue
                if path.name.endswith(".tmp"):
                    continue
                if not path.resolve().is_relative_to(root):
                    raise ValueError("备份素材不能指向数据目录以外")
                archive.write(path, rel.as_posix())
                files[rel.as_posix()] = digest(path)
        with zipfile.ZipFile(temporary) as archive:
            if archive.testzip():
                raise ValueError("冷库备份校验失败")
            # 捕捉备份期间素材被编辑的情况；失败保留已有快照，不发布半份备份。
            for name, expected in files.items():
                with archive.open(name) as entry:
                    if hashlib.file_digest(entry, "sha256").hexdigest() != expected:
                        raise ValueError("素材在备份时变化，请重试")
        os.replace(temporary, target)
        manifest = {"schema": 1, "database_sha256": digest(backup), "files_sha256": digest(target), "files": files}
        staging = Path(str(backup) + ".manifest.json.tmp")
        staging.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(staging, Path(str(backup) + ".manifest.json"))
    finally:
        temporary.unlink(missing_ok=True)


def bundle_status(backup: Path) -> str:
    manifest = Path(str(backup) + ".manifest.json").is_file()
    archive = Path(str(backup) + ".files.zip").is_file()
    if manifest and archive:
        return "complete"
    return "incomplete" if manifest or archive else "database_only"


def stage_files(data_dir: Path, backup: Path, stage: Path, *,
                expected_bundle: str | None = None) -> list[tuple[Path, Path]]:
    manifest_path = Path(str(backup) + ".manifest.json")
    status = bundle_status(backup)
    if expected_bundle and expected_bundle != status:
        raise ValueError("备份配套文件已变化，请重新确认恢复范围")
    if status == "incomplete":
        raise ValueError("备份配套文件不完整，请同时提供清单和压缩包")
    if status == "database_only":
        return []  # 兼容旧数据库备份；恢复不删除当前冷库。
    try:
        manifest: dict[str, Any] = json.loads(manifest_path.read_text(encoding="utf-8"))
        archive_path = Path(str(backup) + ".files.zip")
        if digest(backup) != manifest["database_sha256"] or digest(archive_path) != manifest["files_sha256"]:
            raise ValueError("备份哈希校验失败")
        root = data_dir.resolve()
        moves = []
        with zipfile.ZipFile(archive_path) as archive:
            if archive.testzip():
                raise ValueError("备份冷库损坏")
            for name, expected in manifest["files"].items():
                rel = Path(name)
                target = (root / rel).resolve()
                if not rel.parts or not target.is_relative_to(root) or (rel.parts[0] not in FILE_DIRS and name not in FILE_NAMES):
                    raise ValueError("备份包含非法文件路径")
                if rel.parts[0] == "archives" and target.exists():
                    with archive.open(name) as entry:
                        if hashlib.file_digest(entry, "sha256").hexdigest() != expected:
                            raise ValueError("备份素材哈希校验失败")
                    if digest(target) != expected:
                        raise ValueError("当前原文与备份同名但内容不同，已停止恢复，原文未覆盖")
                    continue
                staged = stage / rel
                staged.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(name) as entry, staged.open("wb") as output:
                    shutil.copyfileobj(entry, output, length=1024**2)
                if digest(staged) != expected:
                    raise ValueError("备份素材哈希校验失败")
                moves.append((staged, target))
        return moves
    except (KeyError, OSError, zipfile.BadZipFile, TypeError, json.JSONDecodeError) as exc:
        raise ValueError("备份配套文件损坏或不完整") from exc


def copy_atomically(source: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    staging = target.with_name(target.name + ".restore-tmp")
    shutil.copy2(source, staging)
    os.replace(staging, target)
