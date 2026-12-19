"""Normalize avatars and share their versions across the two HTTP surfaces."""

import base64
import hashlib
import io
import json
import re
import tempfile
import threading
from pathlib import Path

from PIL import Image, ImageOps

AVATAR_ROLES = ("user", "assistant")
MAX_AVATAR_BYTES = 8 * 1024 * 1024
MAX_AVATAR_BASE64 = 4 * ((MAX_AVATAR_BYTES + 2) // 3)
MAX_AVATAR_DATA = MAX_AVATAR_BASE64 + 128
_LOCK = threading.RLock()


def avatar_path(data_dir: Path, role: str) -> Path | None:
    if role not in AVATAR_ROLES:
        raise ValueError("头像角色无效")
    path = data_dir / "avatars" / f"{role}.png"
    return path if path.is_file() else None


def avatar_versions(data_dir: Path) -> dict[str, str]:
    with _LOCK:
        try:
            meta = json.loads((data_dir / "avatars" / "meta.json").read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError):
            meta = {}
        versions = dict.fromkeys(AVATAR_ROLES, "")
        if isinstance(meta, dict):
            for role in AVATAR_ROLES:
                version = meta.get(role)
                if isinstance(version, str) and re.fullmatch(r"[0-9a-f]{16}", version) and avatar_path(data_dir, role):
                    versions[role] = version
        return versions


def _avatar_png(encoded: str) -> bytes:
    if not isinstance(encoded, str) or len(encoded) > MAX_AVATAR_DATA:
        raise ValueError("头像超过 8 MiB")
    if encoded.startswith("data:"):
        header, _, encoded = encoded.partition(",")
        if not re.fullmatch(r"data:image/[a-zA-Z0-9.+-]+;base64", header):
            raise ValueError("头像数据格式无效")
    if len(encoded) > MAX_AVATAR_BASE64:
        raise ValueError("头像超过 8 MiB")
    raw = base64.b64decode(encoded, validate=True)
    if len(raw) > MAX_AVATAR_BYTES:
        raise ValueError("头像超过 8 MiB")

    try:
        with Image.open(io.BytesIO(raw)) as source:
            if Image.MAX_IMAGE_PIXELS is not None and source.width * source.height > Image.MAX_IMAGE_PIXELS:
                raise ValueError("头像像素过多")
            image = ImageOps.exif_transpose(source)
        has_alpha = any(band in {"A", "a"} for band in image.getbands()) or "transparency" in image.info
        mode = "RGBA" if has_alpha else "RGB"
        size = min(image.width, image.height, 320)
        avatar = ImageOps.fit(image.convert(mode), (size, size), Image.Resampling.LANCZOS)
        avatar.info.clear()
        with io.BytesIO() as output:
            avatar.save(output, "PNG", optimize=True)
            return output.getvalue()
    except (OSError, ValueError, SyntaxError, EOFError, Image.DecompressionBombError) as exc:
        raise ValueError("头像图片格式不受支持或文件损坏") from exc


def _replace(path: Path, raw: bytes) -> None:
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, suffix=".tmp", delete=False) as output:
            temporary = Path(output.name)
            output.write(raw)
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def store_avatar(data_dir: Path, role: str, encoded: str) -> dict[str, str]:
    if role not in AVATAR_ROLES:
        raise ValueError("头像角色无效")
    raw = _avatar_png(encoded)
    directory = data_dir / "avatars"
    with _LOCK:
        directory.mkdir(parents=True, exist_ok=True)
        versions = avatar_versions(data_dir)
        path = directory / f"{role}.png"
        previous = path.read_bytes() if path.is_file() else None
        version = hashlib.sha256(raw).hexdigest()[:16]
        _replace(path, raw)
        versions[role] = version
        try:
            _replace(directory / "meta.json", json.dumps(versions).encode("utf-8"))
        except OSError:
            if previous is None:
                path.unlink(missing_ok=True)
            else:
                _replace(path, previous)
            raise
        return avatar_versions(data_dir)
