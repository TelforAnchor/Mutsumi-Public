"""Prepare a self-contained, local-only scene from the user's Cubism Web SDK and chosen outfit."""
import base64
import hashlib
import io
import json
import os
import tarfile
import tempfile
import threading
from pathlib import Path
from urllib.request import urlopen
from zipfile import ZipFile

from app.desktop.catalog import catalog, load, model_root

STAGE = "companion-stage.html"
_BUILD_LOCK = threading.Lock()
RENDERERS = (
    ("pixi.js","6.5.10","dist/browser/pixi.min.js","f7830312c02742e1a29a31ac3ff3fdf3b264d8a772a0678b9a07a3b6d77474a0"),
    ("pixi-live2d-display","0.4.0","dist/cubism4.min.js","60831e21bf7e53c0dc81a780fe2f5ba5157f790f316ab692de2d66b622d7dab5"),
)


def renderers(cache):
    cache.mkdir(parents=True,exist_ok=True)
    scripts, notices = [], []
    for package,version,member,digest in RENDERERS:
        name = f"{package}-{version}.tgz"
        path = cache/name
        blob = path.read_bytes() if path.is_file() else b""
        if hashlib.sha256(blob).hexdigest() != digest:
            with urlopen(f"https://registry.npmjs.org/{package}/-/{name}",timeout=25) as stream:
                blob = stream.read(5*1024*1024)
            if hashlib.sha256(blob).hexdigest() != digest:
                raise ValueError("渲染依赖校验失败，请重新获取")
            path.write_bytes(blob)
        with tarfile.open(fileobj=io.BytesIO(blob),mode="r:gz") as archive:
            scripts.append(archive.extractfile("package/"+member).read())
            notices.append(archive.extractfile("package/LICENSE").read().decode())
    return scripts, notices


def outfit(item):
    path = Path(item["path"]).resolve()
    model = json.loads(path.read_text("utf8"))
    refs = model["FileReferences"]
    assets = {}
    budget = 96*1024*1024
    def asset(name,suffix):
        nonlocal budget
        target = (path.parent/name).resolve()
        if not target.is_relative_to(path.parent) or target.suffix.lower()!=suffix or not target.is_file():
            raise ValueError("模型引用缺失或超出服装目录")
        if name not in assets:
            budget -= target.stat().st_size
            if budget < 0:
                raise ValueError("当前服装超过 96 MiB，手机无法载入")
            raw = target.read_bytes()
            if suffix == ".moc3" and not raw.startswith(b"MOC3"):
                raise ValueError("无效的 Cubism 模型")
            assets[name] = base64.b64encode(raw).decode("ascii")
    asset(refs["Moc"],".moc3")
    for name in refs["Textures"]:
        asset(name, ".png")
    for field in ("Physics","Pose","DisplayInfo","UserData"):
        if refs.get(field):
            asset(refs[field], ".json")
    for entry in refs.get("Expressions", []):
        asset(entry["File"], ".json")
    for entries in refs.get("Motions",{}).values():
        for entry in entries:
            entry.pop("Sound",None)
            asset(entry["File"],".json")
    return model,assets


def prepare(data, sdk, *, cache=None, filename=STAGE):
    with _BUILD_LOCK:
        cfg = load(data)
        items = catalog(model_root(cfg,data))
        item = next((i for i in items if i["id"]==cfg["model"]),None)
        if item is None:
            raise ValueError("请在桌宠设置中选择本机已导入的服装")
        model,assets = outfit(item)
        with ZipFile(sdk) as archive:
            options = [i for i in archive.infolist() if i.filename.rsplit("/",1)[-1]=="live2dcubismcore.min.js"
                       and "core" in i.filename.lower().split("/") and 0<i.file_size<6*1024*1024]
            if not options:
                raise ValueError("此 ZIP 缺少 Cubism Core for Web")
            core = archive.read(min(options,key=lambda i:len(i.filename)))
            if b"Live2DCubismCore" not in core:
                raise ValueError("无法识别 Cubism Core for Web")
        js,notices = renderers(cache or data/"cache"/"companion-renderers")
        payload = dict(label=item["label"], model=model, assets=assets, licenses=notices,
                       scripts=[base64.b64encode(code).decode("ascii") for code in (core,*js)])
        # JSON stays inside a non-executable script element, including user model labels.
        serialized = json.dumps(payload,ensure_ascii=True,separators=(",",":")).replace("<","\\u003c")
        template = Path(__file__).with_name("companion-stage.html").read_text("utf8")
        with tempfile.NamedTemporaryFile(dir=data,mode="w",encoding="utf8",delete=False,suffix=".part") as out:
            temp = Path(out.name)
            try:
                out.write(template.replace("__STAGE_PAYLOAD__", serialized))
            except BaseException:
                out.close()
                temp.unlink(missing_ok=True)
                raise
        target = data / filename
        try:
            os.replace(temp, target)
        finally:
            temp.unlink(missing_ok=True)
        return {"outfit": item["label"], "bytes": target.stat().st_size}
