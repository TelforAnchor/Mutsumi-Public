"""Owner's picture picker. Only explicit sends enter the conversation media store."""
import base64
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import re
import tempfile

from PIL import Image

LIMIT = 8 * 1024 * 1024


def library(ctx):
    folder = ctx.settings.data_dir / "user-stickers"
    if folder.is_symlink() or folder.resolve().parent != ctx.settings.data_dir.resolve():
        raise ValueError("个人库路径无效")
    return folder


def entries(ctx):
    for path in sorted(library(ctx).glob("*.img"), reverse=True):
        if not path.is_symlink() and path.is_file() and re.fullmatch("[a-f0-9]{64}", path.stem):
            yield {"key": "u-" + path.stem, "name": "我的表情", "mine": True}, path
    root = ctx.settings.stickers_dir.resolve()
    for item in ctx.visuals.catalog():
        if item.get("duplicate"):
            continue
        path = (root / item["file"]).resolve()
        if path.is_relative_to(root):
            yield {"key": "s-" + item["key"], "name": item["tag"], "mine": False}, path


def check(raw):
    if not 0 < len(raw) <= LIMIT:
        raise ValueError("表情需在 8 MiB 以内")
    try:
        with Image.open(BytesIO(raw), formats=["PNG", "JPEG", "GIF", "WEBP", "BMP"]) as im:
            if im.width * im.height > 16_000_000:
                raise ValueError("图片尺寸过大")
            im.verify()
    except (OSError, Image.DecompressionBombError, SyntaxError) as exc:
        raise ValueError("表情图片不可用") from exc


def picker(ctx, method, key="", data=None, thumb=False):
    if method == "POST" and not key:
        if not isinstance(data, str) or len(data) > 4 * ((LIMIT + 2) // 3):
            raise ValueError("图片无效或过大")
        raw = base64.b64decode(data, validate=True)
        check(raw)
        digest = sha256(raw).hexdigest()
        folder = library(ctx)
        folder.mkdir(parents=True, exist_ok=True)
        target = folder / (digest + ".img")
        if not target.exists():
            tmp = tempfile.NamedTemporaryFile(dir=folder, delete=False)
            try:
                with tmp:
                    tmp.write(raw)
                Path(tmp.name).replace(target)
            finally:
                Path(tmp.name).unlink(missing_ok=True)
        return {"key": "u-" + digest}
    if method == "GET" and not key:
        return {"items": [item for item, _ in entries(ctx)]}
    if not re.fullmatch("[su]-[a-f0-9]{64}", key):
        raise ValueError("无效表情编号")
    if method == "DELETE" and key.startswith("u-"):
        (library(ctx) / (key[2:] + ".img")).unlink(missing_ok=True)
        return {"ok": True}
    if method != "GET":
        raise ValueError("这里只能移除自己的表情")
    path = next((path for item, path in entries(ctx) if item["key"] == key), None)
    if not path:
        raise FileNotFoundError
    raw = path.read_bytes()
    if sha256(raw).hexdigest() != key[2:]:
        raise FileNotFoundError
    check(raw)
    with Image.open(BytesIO(raw)) as im:
        if not thumb and im.format != "BMP":
            return raw
        if thumb:
            im.thumbnail((176, 176))
        buffer = BytesIO()
        im.convert("RGBA").save(buffer, format="PNG")
        return buffer.getvalue()
