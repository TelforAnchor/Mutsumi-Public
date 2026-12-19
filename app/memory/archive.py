"""原始对话冷库：内容寻址、原子发布，失败必须保留原始消息。"""
from __future__ import annotations

import gzip
import hashlib
import json
import os
import re
import uuid
from collections.abc import Iterable
from datetime import datetime
from pathlib import Path
from typing import Any


def archive_rows(messages: Iterable[Any]) -> list[dict[str, Any]]:
    rows = []
    for message in messages:
        row = {key: getattr(message, key, default) for key, default in
               (("id", 0), ("role", ""), ("name", ""), ("iso", ""), ("content", ""))}
        delivery = getattr(message, "delivery", None)
        if delivery:
            row["delivery"] = delivery
        rows.append(row)
    return rows


def batch_identity(world_id: str, messages: Iterable[Any]) -> str:
    payload = json.dumps([world_id, archive_rows(messages)], ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _path(data_dir: Path | str, ref: str) -> Path:
    root = Path(data_dir).resolve()
    path = (root / ref).resolve()
    if not path.is_relative_to(root / "archives"):
        raise ValueError("archive reference outside archives")
    return path


def verify_raw_archive(data_dir: Path | str, ref: str, *, expected: list[dict] | None = None,
                       digest: str = "") -> list[dict[str, Any]]:
    path = _path(data_dir, ref)
    raw = path.read_bytes()
    if digest and hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError("archive hash mismatch")
    rows = [json.loads(line) for line in gzip.decompress(raw).decode("utf-8").splitlines() if line]
    if any(not isinstance(row, dict) for row in rows) or (expected is not None and rows != expected):
        raise ValueError("archive coverage mismatch")
    return rows


def write_raw_archive(data_dir: Path | str, world_id: str, messages: Iterable[Any], *,
                      now: datetime | None = None) -> str:
    items = list(messages)
    rows = archive_rows(items)
    identity = batch_identity(world_id, items)
    stamp = now or (datetime.fromisoformat(str(rows[0]["iso"])) if rows else datetime.now())
    safe = re.sub(r"[^0-9A-Za-z_-]+", "_", world_id)[:40] or "world"
    ref = f"archives/{stamp:%Y-%m}/{safe}-{identity}.jsonl.gz"
    target = _path(data_dir, ref)
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        verify_raw_archive(data_dir, ref, expected=rows)
        return ref
    raw = "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows).encode("utf-8")
    temporary = target.with_name(target.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        with temporary.open("xb") as handle:
            handle.write(gzip.compress(raw, mtime=0))
            handle.flush()
            os.fsync(handle.fileno())
        verify_raw_archive(data_dir, temporary.relative_to(Path(data_dir).resolve()).as_posix(), expected=rows)
        os.replace(temporary, target)
        verify_raw_archive(data_dir, ref, expected=rows)
    finally:
        temporary.unlink(missing_ok=True)
    return ref


def read_raw_archive(data_dir: Path | str, ref: str) -> list[dict[str, Any]]:
    if not ref:
        return []
    try:
        return verify_raw_archive(data_dir, ref)
    except (OSError, ValueError, EOFError, UnicodeError):
        return []
