"""Resumable, bounded parallel HTTP downloads, with size and optional SHA256 checks."""
import hashlib
import json
import re
import shutil
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path


def curl(*args):
    return subprocess.run(["curl.exe", "-f", "-sS", "-L", "--connect-timeout", "15",
                           "--max-time", "240", "--speed-limit", "1024", "--speed-time", "30",
                           "--retry", "3", "--retry-all-errors", "--retry-delay", "2", *map(str, args)],
                          check=True, capture_output=True).stdout


def get_json(url):
    return json.loads(curl(url))


def sha256(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as source:
        while block := source.read(4 * 1024 * 1024):
            digest.update(block)
    return digest.hexdigest()


def download(url, path, size=None, digest=None):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if size is None:
        headers = curl("-I", url).decode("utf-8", errors="replace")
        matches = re.findall(r"(?im)^content-length:\s*(\d+)", headers)
        if not matches:
            raise ValueError("Download size is unavailable")
        size = int(matches[-1])
        hashes = re.findall(r"(?im)^x-amz-meta-checksum-sha256:\s*([0-9a-f]{64})", headers)
        digest = digest or (hashes[-1] if hashes else None)
    if path.exists() and path.stat().st_size == size and (not digest or sha256(path) == digest):
        return
    parts = path.with_name(path.name + ".parts")
    parts.mkdir(exist_ok=True)
    width = 16 * 1024 * 1024

    def piece(start):
        end = min(start + width, size) - 1
        target = parts / str(start)
        expected = end-start+1
        if target.exists() and target.stat().st_size == expected:
            return target
        temporary = target.with_suffix(".partial")
        headers = target.with_suffix(".headers")
        for attempt in range(5):
            try:
                curl("-r", f"{start}-{end}", "-D", headers, "-o", temporary, url)
                response = headers.read_text(encoding="utf-8", errors="replace")
                ranges = re.findall(r"(?im)^content-range:\s*bytes\s+(\d+)-(\d+)/(\d+)", response)
                if not ranges or tuple(map(int,ranges[-1])) != (start,end,size) or temporary.stat().st_size != expected:
                    raise ValueError("Server did not return the requested range")
                break
            except (subprocess.CalledProcessError, ValueError):
                if attempt == 4:
                    raise
                print(f"retry {path.name} bytes {start}-{end}",flush=True)
                time.sleep(2)
        temporary.replace(target)
        print(f"{path.name}: verified bytes {start}-{end}", flush=True)
        return target

    with ThreadPoolExecutor(max_workers=8) as pool:
        ordered = list(pool.map(piece, range(0,size,width)))
    temporary = path.with_name(path.name + ".assembling")
    with temporary.open("wb") as output:
        for part in ordered:
            with part.open("rb") as source:
                shutil.copyfileobj(source,output)
    if temporary.stat().st_size != size or (digest and sha256(temporary) != digest):
        raise ValueError("Download integrity check failed")
    temporary.replace(path)
    print("verified complete",path.name,flush=True)
