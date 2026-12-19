"""Verify, rehearse, or migrate a Mutsumi data generation. Never start a production writer."""
import argparse
import hashlib
import json
import os
import shutil
import sqlite3
import ssl
import tempfile
import time
from contextlib import closing
from pathlib import Path, PureWindowsPath

INDEX = ".restore-v1.json"
CONTROL = "client-pair/control.db"
ROOTS = {"media", "stickers", "video", "archives"}
FILES = {"mutsumi.db", "owner-binding.json", "routine_schedule.json", "companion-stage.html",
         CONTROL, "client-pair/local.crt", "client-pair/local.key"}


def checked(root, name):
    parts = name.split("/")
    if (name not in FILES and parts[0] not in ROOTS or any(
            not part or part in {".", ".."} or part.endswith((" ", ".")) or ":" in part
            or chr(92) in part or PureWindowsPath(part).is_reserved() for part in parts)):
        raise ValueError("迁移清单含非法路径")
    p = root.joinpath(*parts)
    if p.resolve() != p or not p.is_file():
        raise ValueError("镜像文件缺失或越界")
    return p


def digest(p):
    with p.open("rb") as stream:
        return [p.stat().st_size, hashlib.file_digest(stream, "sha256").hexdigest()]


def inventory(root):
    files = {}
    for folder, dirs, names in os.walk(root, onerror=lambda e: (_ for _ in ()).throw(e)):
        directory = Path(folder)
        if directory == root:
            dirs[:] = [d for d in dirs if d in ROOTS or d == "client-pair"]
        for d in dirs:
            if (directory/d).resolve() != directory/d:
                raise ValueError("镜像不得包含目录链接")
        for filename in names:
            name = (directory/filename).relative_to(root).as_posix()
            if name in FILES or name.split("/")[0] in ROOTS:
                if name.endswith(("-wal", "-shm", ".part")):
                    raise ValueError("镜像含未完成文件")
                files[name] = digest(checked(root, name))
    return files


def database(path):
    with closing(sqlite3.connect(path.as_uri()+"?mode=ro&immutable=1", uri=True)) as db:
        if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)] or db.execute("PRAGMA foreign_key_check").fetchone():
            raise ValueError("数据库完整性或外键校验失败")
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        result = {t: db.execute("SELECT count(*) FROM "+t).fetchone()[0]
                  for t in ("messages", "memory_packets", "episodes", "events") if t in tables}
        if "control" in tables:
            result["owner"], result["phase"] = db.execute("SELECT owner,phase FROM control WHERE slot=1").fetchone()
            result["unsettled"] = db.execute("SELECT count(*) FROM events WHERE state IN ('queued','running','interrupted')").fetchone()[0]
        return result


def inspect(root, *, seal=False, legacy=False):
    root = Path(root).resolve(strict=True)
    index = root/INDEX
    if index.is_symlink() or (not seal and not legacy and not index.is_file()):
        raise ValueError("缺少可验证的镜像清单")
    files = inventory(root)
    if not {"mutsumi.db", CONTROL} <= files.keys():
        raise ValueError("缺少主库或配对库")
    manifest = {"format": 1, "files": files}
    if index.exists() and json.loads(index.read_text("utf8")) != manifest:
        raise ValueError("文件清单或摘要不一致")
    report = {"files": len(files), "bytes": sum(row[0] for row in files.values()),
              "main": database(root/"mutsumi.db"), "pair": database(root/CONTROL)}
    if "client-pair/local.crt" in files or "client-pair/local.key" in files:
        ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_cert_chain(
            root/"client-pair/local.crt", root/"client-pair/local.key", password="")
    report["sealed"] = index.is_file() or seal
    if seal and not index.exists():
        with index.open("x", encoding="utf8") as f:
            json.dump(manifest, f, sort_keys=True)
            f.flush()
            os.fsync(f.fileno())
    return files, report


def restore(source, target, *, legacy=False):
    source = Path(source).resolve(strict=True)
    target = Path(target).absolute()
    if target.exists() or target.is_symlink() or target.resolve().is_relative_to(source):
        raise ValueError("恢复目标必须是镜像外尚不存在的新目录")
    files, report = inspect(source, legacy=legacy)
    if shutil.disk_usage(target.parent).free < report["bytes"] + 256*1024**2:
        raise OSError("恢复空间不足")
    with tempfile.TemporaryDirectory(dir=target.parent, prefix=".restore-") as temp:
        stage = Path(temp).resolve()/"data"
        stage.mkdir(mode=0o700)
        for name in files:
            out = stage/name
            out.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(checked(source, name), out)
            out.chmod(0o600)
        if inspect(stage, legacy=True)[0] != files:
            raise ValueError("迁移后校验失败")
        if target.exists() or target.is_symlink():
            raise FileExistsError("目标目录已被占用")
        stage.rename(target)
    return report


def drill(source):
    with tempfile.TemporaryDirectory(prefix="mutsumi-drill-") as d:
        target = Path(d)/"data"
        result = restore(source, target, legacy=True)
        result["at"] = int(time.time())
        return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--restore-to", type=Path)
    args = parser.parse_args()
    print(json.dumps(restore(args.source, args.restore_to) if args.restore_to else drill(args.source)))
