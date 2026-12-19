"""Original client pictures, addressed by their bytes, never by a remote-supplied local path."""
import base64
import os
import re
import tempfile
from hashlib import sha256
from io import BytesIO
from pathlib import Path

from PIL import Image, UnidentifiedImageError

from app.vision.recognize import MAX_IMAGE_BYTES


def picture_path(data:Path,key:str)->Path:
    if not isinstance(key,str) or not re.fullmatch(r"[0-9a-f]{64}",key):
        raise ValueError("图片编号无效")
    return data/"media"/"companion-pictures"/key

def store_picture(data:Path,encoded:str)->str:
    if not isinstance(encoded,str) or len(encoded)>4*((MAX_IMAGE_BYTES+2)//3):
        raise ValueError("原图超过识图模块的 8 MiB 上限")
    raw=base64.b64decode(encoded,validate=True)
    if not raw or len(raw)>MAX_IMAGE_BYTES:
        raise ValueError("图片大小无效")
    key=sha256(raw).hexdigest()
    target=picture_path(data,key)
    if target.is_file():
        return key
    try:
        with Image.open(BytesIO(raw),formats=["JPEG","PNG","WEBP","GIF"]) as image:
            image.verify()
    except (OSError,UnidentifiedImageError,Image.DecompressionBombError) as exc:
        raise ValueError("图片格式不受支持或文件损坏") from exc
    target.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=target.parent,delete=False,suffix=".part") as fp:
        temp=Path(fp.name)
        try:
            fp.write(raw)
            fp.flush()
            os.fsync(fp.fileno())
        finally:
            fp.close()
    try:
        os.replace(temp,target)
    finally:
        temp.unlink(missing_ok=True)
    return key

def validate_pictures(data:Path,body:dict):
    for field in ("picture","original"):
        if field in body and not picture_path(data,body[field]).is_file():
            raise ValueError("仍有图片等待上传")
    if body.get("original") and not body.get("picture"):
        raise ValueError("合照缺少成片")
