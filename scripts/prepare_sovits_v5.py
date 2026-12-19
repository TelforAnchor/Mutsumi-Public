"""Prepare isolated V5 model files; existing voice package is the source of text encoders."""
import hashlib
import shutil
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from voice_download import download as fetch
from voice_download import get_json

ROOT = Path(__file__).resolve().parents[1] / "data"
TARGET = ROOT / "GPT-SoVITS-v5"
OLD = ROOT / "GPT-SoVITS"
MODELS = TARGET / "GPT_SoVITS/pretrained_models"
FILES = ("s1v3.ckpt", "gsv-v5-pretrained/s2Gv5turbo.pth", "gsv-v5-pretrained/vocoder.pth")


def download(name):
    destination = MODELS / name
    destination.parent.mkdir(parents=True, exist_ok=True)
    url = "https://huggingface.co/lj1995/GPT-SoVITS/resolve/main/" + name + "?download=true"
    api = "https://huggingface.co/api/models/lj1995/GPT-SoVITS/tree/main/" + (name.rsplit("/", 1)[0] if "/" in name else "")
    listing = get_json(api)
    entry = next(item for item in listing if item["path"] == name)
    expected = entry.get("lfs", {}).get("oid")
    if (destination.exists() and destination.stat().st_size == entry["size"]
            and (not expected or hashlib.sha256(destination.read_bytes()).hexdigest() == expected)):
        print("verified", name, flush=True)
        return
    fetch(url,destination,entry["size"],expected)
    print("downloaded and verified", name, flush=True)


if __name__ == "__main__":
    for directory in ("chinese-roberta-wwm-ext-large", "chinese-hubert-base", "fast_langdetect"):
        source = OLD / "GPT_SoVITS/pretrained_models" / directory
        if source.exists():
            shutil.copytree(source, MODELS / directory, dirs_exist_ok=True)
    with ThreadPoolExecutor(max_workers=3) as pool:
        list(pool.map(download, FILES))
