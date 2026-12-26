"""Run the local GPT-SoVITS worker and pull verified cloud backups and mirrors."""

from __future__ import annotations

import argparse
import asyncio
import base64
import datetime as dt
import gzip
import hashlib
import hmac
import http.client
import json
import logging
import math
import os
import platform
import re
import shutil
import sqlite3
import ssl
import sys
import tempfile
import threading
import time
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path, PureWindowsPath
from typing import TYPE_CHECKING
from urllib.parse import parse_qs, urlencode, urlsplit

if TYPE_CHECKING:
    from app.tts import TTSService

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CONFIG = Path.home() / ".mutsumi-public" / "edge-worker.json"
DEFAULT_BACKUP_DIR = DEFAULT_CONFIG.parent / "cloud-backups"
DEFAULT_BACKUP_KEEP = 3
BACKUP_NAME = re.compile(r"mutsumi-cloud-\d{8}-\d{6}\.db")
SHA256_HEX = re.compile(r"[0-9a-f]{64}")
BACKUP_PUBLISH_LOCK = threading.Lock()
MAX_TTS_AUDIO_BYTES = 12 * 1024 * 1024
MAX_MIRROR_FILE_BYTES = 32 * 1024**3
MIRROR_CONTROL_DB = "client-pair/control.db"
MIRROR_PRIVATE_KEY = "client-pair/local.key"
log = logging.getLogger("local_edge_worker")


class WorkerHTTPError(OSError):
    def __init__(self, status: int, detail: str):
        self.status = status
        super().__init__(f"HTTP {status}: {detail}")


def verify_pin(cert: bytes | None, pin: str) -> None:
    if not cert or not hmac.compare_digest(hashlib.sha256(cert).hexdigest(), pin):
        raise ssl.SSLCertVerificationError("云端 TLS 证书 SHA-256 指纹不匹配")


class PinnedHTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, host: str, port: int, *, context: ssl.SSLContext, pin: str, timeout: float):
        super().__init__(host, port, context=context, timeout=timeout)
        self.pin = pin

    def connect(self) -> None:
        super().connect()
        try:
            verify_pin(self.sock.getpeercert(binary_form=True), self.pin)
        except ssl.SSLError:
            self.close()
            raise


class PinnedClient:
    def __init__(self, url: str, pin: str, token: str = ""):
        parsed = urlsplit(url)
        if (
            parsed.scheme != "https" or not parsed.hostname or parsed.username is not None
            or parsed.path not in ("", "/") or parsed.query or parsed.fragment or parsed.port == 0
        ):
            raise ValueError("url 必须为 https://主机[:端口]")
        self.pin = pin.strip().lower()
        if not SHA256_HEX.fullmatch(self.pin):
            raise ValueError("pin 必须是 64 位十六进制 SHA-256 指纹")
        self.url = url.rstrip("/")
        self.host, self.port = parsed.hostname, parsed.port or 443
        self.token = token
        self._tls: ssl.SSLContext | None = None
        self._tls_lock = threading.Lock()

    def _context(self) -> ssl.SSLContext:
        with self._tls_lock:
            if self._tls is None:
                # This TLS-only probe sends no HTTP data. Trust its certificate only after checking the invite pin.
                cert = ssl.get_server_certificate((self.host, self.port), ssl.PROTOCOL_TLS_CLIENT, timeout=5)
                verify_pin(ssl.PEM_cert_to_DER_cert(cert), self.pin)
                context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
                context.minimum_version = ssl.TLSVersion.TLSv1_2
                context.check_hostname = False  # The invitation identifies the peer by its exact certificate.
                context.load_verify_locations(cadata=cert)
                self._tls = context
            return self._tls

    @contextmanager
    def request(
        self, method: str, path: str, body: dict | None = None, *, timeout: float = 35,
    ) -> Iterator[http.client.HTTPResponse]:
        headers = {"Authorization": f"Bearer {self.token}"} if self.token else {}
        raw = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
        with closing(PinnedHTTPSConnection(
            self.host, self.port, context=self._context(), pin=self.pin, timeout=timeout,
        )) as connection:
            connection.request(method, path, raw, headers)
            with closing(connection.getresponse()) as response:
                if response.status != 200:
                    raise WorkerHTTPError(response.status, response.read(4096).decode("utf-8", errors="replace"))
                yield response

    def post(self, path: str, body: dict) -> dict:
        with self.request("POST", path, body) as response:
            return json.loads(response.read(64 * 1024))

    @classmethod
    def pair(cls, uri: str, name: str) -> PinnedClient:
        parsed = urlsplit(uri.strip())
        if (parsed.scheme, parsed.netloc, parsed.path) != ("mutsumi", "pair", ""):
            raise ValueError("需要 mutsumi://pair 配对邀请")
        query = parse_qs(parsed.query)
        try:
            host, pin, port, invite = (query[key][0] for key in ("host", "pin", "port", "invite"))
        except KeyError as exc:
            raise ValueError("配对邀请缺少地址、端口、指纹或邀请码") from exc
        if not re.fullmatch(r"[a-zA-Z0-9.-]+", host) or not re.fullmatch(r"[0-9]{1,5}", port):
            raise ValueError("配对邀请地址或端口无效")
        client = cls(f"https://{host}:{port}", pin)
        client.token = client.post("/pair", {"invite": invite, "name": name})["token"]
        return client


def download_verified_backup(client: PinnedClient, backup_dir: str | Path, *, keep: int = DEFAULT_BACKUP_KEEP) -> Path:
    if keep < 1:
        raise ValueError("keep 必须至少为 1")
    directory = Path(backup_dir).expanduser()
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = None
    try:
        with client.request("GET", "/worker/backup/db", timeout=300) as response:
            expected = response.getheader("X-Backup-Sha256", "").lower()
            raw_bytes = response.getheader("X-Backup-Raw-Bytes", "")
            if not SHA256_HEX.fullmatch(expected) or not re.fullmatch(r"[1-9][0-9]{0,19}", raw_bytes):
                raise ValueError("备份缺少有效的 SHA-256 或原始大小")
            expected_size = int(raw_bytes)
            digest, size = hashlib.sha256(), 0
            with (
                tempfile.NamedTemporaryFile(dir=directory, prefix=".mutsumi-cloud-", suffix=".part", delete=False) as target,
                gzip.GzipFile(fileobj=response) as compressed,
            ):
                temporary = Path(target.name)
                if shutil.disk_usage(directory).free < expected_size + 256 * 1024**2:
                    raise OSError("可用磁盘不足，保留现有备份")
                while block := compressed.read(1024 * 1024):
                    size += len(block)
                    if size > expected_size:
                        raise ValueError("备份原始大小不匹配")
                    digest.update(block)
                    target.write(block)
                if size != expected_size:
                    raise ValueError("备份原始大小不匹配")
                if not hmac.compare_digest(digest.hexdigest(), expected):
                    raise ValueError("备份 SHA-256 不匹配")
                target.flush()
                os.fsync(target.fileno())
        with closing(sqlite3.connect(temporary.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise ValueError("备份 SQLite integrity_check 失败")

        with BACKUP_PUBLISH_LOCK:
            timestamp = dt.datetime.now(dt.UTC).replace(microsecond=0)
            while True:
                final = directory / f"mutsumi-cloud-{timestamp:%Y%m%d-%H%M%S}.db"
                try:
                    # Publish atomically without replacing a backup made in the same second.
                    os.link(temporary, final)
                    break
                except FileExistsError:
                    timestamp += dt.timedelta(seconds=1)
            previous = sorted(
                (path for path in directory.iterdir() if path != final and BACKUP_NAME.fullmatch(path.name) and path.is_file()),
                reverse=True,
            )
            for old in previous[keep - 1:]:
                old.unlink(missing_ok=True)
        return final
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _mirror_destination(root: Path, relative: str) -> Path:
    parts = relative.split("/")
    if any(c in relative for c in ("\\", "\0", ":")) or any(part in ("", ".", "..") for part in parts):
        raise ValueError("镜像文件路径无效")
    if os.name == "nt" and any(
        part.endswith((" ", ".")) or PureWindowsPath(part).is_reserved() for part in parts
    ):
        raise ValueError("镜像文件路径无效")
    destination = root.joinpath(*parts)
    resolved = destination.resolve()
    if not resolved.is_relative_to(root) or resolved != destination:
        raise ValueError("镜像文件路径越界")
    return resolved


@contextmanager
def _mirror_part(destination: Path) -> Iterator[Path]:
    destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.NamedTemporaryFile(dir=destination.parent, prefix=".mirror-", suffix=".part", delete=False) as file:
        temporary = Path(file.name)
    try:
        yield temporary
        temporary.replace(destination)
    finally:
        temporary.unlink(missing_ok=True)


def _download_mirror_file(
    client: PinnedClient, relative: str, destination: Path, size: int, sha256: str, *, dynamic: bool,
) -> None:
    query = urlencode({"path": relative})
    with client.request("GET", f"/worker/backup/file?{query}", timeout=300) as response:
        expected = response.getheader("X-Backup-Sha256", "").lower()
        raw_bytes = response.getheader("X-Backup-Raw-Bytes", "")
        if not SHA256_HEX.fullmatch(expected) or not re.fullmatch(r"[0-9]{1,12}", raw_bytes):
            raise ValueError(f"镜像响应缺少有效的 SHA-256 或大小：{relative}")
        expected_size = int(raw_bytes)
        if expected_size > MAX_MIRROR_FILE_BYTES:
            raise ValueError(f"镜像文件超过大小上限：{relative}")
        if not dynamic and (expected_size != size or not hmac.compare_digest(expected, sha256)):
            raise ValueError(f"镜像响应大小或 SHA-256 与清单不匹配：{relative}")

        destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        if shutil.disk_usage(destination.parent).free < expected_size + 256 * 1024**2:
            raise OSError("本地磁盘空间不足，保留已有镜像")
        digest, received = hashlib.sha256(), 0
        with _mirror_part(destination) as temporary:
            with temporary.open("wb") as target:
                while block := response.read(1024 * 1024):
                    received += len(block)
                    if received > expected_size:
                        raise ValueError(f"镜像文件大小不匹配：{relative}")
                    digest.update(block)
                    target.write(block)
                if received != expected_size or not hmac.compare_digest(digest.hexdigest(), expected):
                    raise ValueError(f"镜像文件大小或 SHA-256 不匹配：{relative}")
                target.flush()
                os.fsync(target.fileno())
            if relative.lower().endswith(".db"):
                uri = temporary.as_uri() + "?mode=ro&immutable=1"
                with closing(sqlite3.connect(uri, uri=True)) as db:
                    if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                        raise ValueError(f"镜像 SQLite integrity_check 失败：{relative}")
            if relative == MIRROR_PRIVATE_KEY and os.name == "posix":
                temporary.chmod(0o600)


def _prune_shared_originals(root: Path, seen: set[Path]) -> int | None:
    try:
        originals = _mirror_destination(root, "media/shared-originals")
    except ValueError:
        return None
    if not originals.is_dir():
        return None

    pruned = 0
    for folder, directories, files in os.walk(originals):
        parent = Path(folder)
        # Skip links and junctions, including those that point elsewhere in the mirror.
        directories[:] = [
            name for name in directories if not (parent / name).is_symlink() and (parent / name).resolve() == parent / name
        ]
        for name in files:
            candidate = parent / name
            if (candidate not in seen and not candidate.is_symlink()
                    and candidate.resolve() == candidate and candidate.is_file()):
                try:
                    candidate.unlink()
                except FileNotFoundError:
                    continue
                pruned += 1
    return pruned


def sync_cloud_mirror(client: PinnedClient, mirror_dir: str | Path, *, previous=None) -> dict[str, int]:
    root = Path(mirror_dir).expanduser().resolve()
    with client.request("GET", "/worker/backup/manifest", timeout=300) as response:
        manifest = json.load(response)
    if not isinstance(manifest, dict) or not isinstance(files := manifest.get("files"), list):
        raise ValueError("镜像文件清单无效")

    seen = set()
    stats = {"total": len(files), "downloaded": 0, "skipped": 0}
    for entry in files:
        if not isinstance(entry, dict):
            raise ValueError("镜像文件清单项无效")
        relative, size, sha256 = entry.get("path"), entry.get("size"), entry.get("sha256")
        if (
            not isinstance(relative, str) or type(size) is not int or not 0 <= size <= MAX_MIRROR_FILE_BYTES
            or not isinstance(sha256, str) or not SHA256_HEX.fullmatch(sha256)
        ):
            raise ValueError("镜像文件清单项无效")
        destination = _mirror_destination(root, relative)
        if destination in seen:
            raise ValueError(f"镜像文件清单路径重复：{relative}")
        seen.add(destination)
        if previous and relative != MIRROR_CONTROL_DB:
            old = _mirror_destination(previous, relative)
            if old.is_file() and old.stat().st_size == size:
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(old, destination)
        if destination.is_file() and destination.stat().st_size == size:
            with destination.open("rb") as existing:
                matches = hmac.compare_digest(hashlib.file_digest(existing, "sha256").hexdigest(), sha256)
            if matches:
                if relative == MIRROR_PRIVATE_KEY and os.name == "posix":
                    destination.chmod(0o600)
                stats["skipped"] += 1
                continue

        dynamic = relative == MIRROR_CONTROL_DB and entry.get("dynamic") is True
        for attempt in range(3):
            try:
                _download_mirror_file(client, relative, destination, size, sha256, dynamic=dynamic)
                break
            except (TimeoutError, ConnectionError) as exc:
                if attempt == 2:
                    raise
                log.warning("镜像单文件临时重试 %s (%d/3): %s", relative, attempt + 1, exc)
                time.sleep(1.0 * (attempt + 1))
        stats["downloaded"] += 1
    # Keep the legacy stats shape for mirrors that have no originals directory to scan.
    if (pruned := _prune_shared_originals(root, seen)) is not None:
        stats["pruned"] = pruned
    return stats


MIRROR_LOCK = threading.Lock()


def _recover_generation(directory):
    current = _mirror_destination(directory, "latest-mirror")
    old = _mirror_destination(directory, ".mirror-previous")
    if old.exists() and not current.exists():
        old.rename(current)
    return current, old


def _mirror_latest_backup(client: PinnedClient, backup: Path) -> dict[str, int]:
    if __package__:
        from scripts.cloud_recovery import INDEX, inspect
    else:
        from cloud_recovery import INDEX, inspect
    directory = backup.parent.resolve()
    with MIRROR_LOCK, tempfile.TemporaryDirectory(dir=directory, prefix=".incoming-") as temp:
        current, old = _recover_generation(directory)
        if shutil.disk_usage(directory).free < backup.stat().st_size + 256 * 1024**2:
            raise OSError("本地空间不足，保留上次数据库镜像")
        stage = Path(temp).resolve()/"generation"
        stage.mkdir(mode=0o700)
        shutil.copyfile(backup, stage/"mutsumi.db")
        stats = sync_cloud_mirror(client, stage, previous=current)
        files, _ = inspect(stage, seal=True)
        if len(files) != stats["total"] + 1:
            raise ValueError("配套文件清单数量不符")
        def retire():
            # Preserve legacy and user-added material. Reclaim only complete, managed generations.
            managed = False
            if (old/INDEX).is_file():
                try:
                    listed, _ = inspect(old)
                    actual = {p.relative_to(old).as_posix() for p in old.rglob("*")
                              if not p.is_dir() or p.resolve()!=p}
                    managed = actual == set(listed) | {INDEX}
                except (OSError, ValueError, sqlite3.Error):
                    pass
            if managed:
                shutil.rmtree(old)
            else:
                old.rename(directory / (".legacy-mirror-" + str(time.time_ns())))

        if old.exists():
            inspect(current, legacy=True)
            retire()
        if current.exists():
            current.rename(old)
        try:
            stage.rename(current)
        except BaseException:
            _recover_generation(directory)
            raise
        if old.exists():
            retire()
        return stats



async def tts_loop(client: PinnedClient, service: TTSService) -> None:
    # Keep only short-lived, unconfirmed audio in memory. Old servers never issue a play receipt.
    pending = {}
    while True:
        try:
            await service.release_idle()
            tick = time.monotonic()
            pending = {k: v for k, v in pending.items() if v[0] > tick and v[1] == service.watch_generation}
            response = await asyncio.to_thread(client.post, "/worker/tts/poll", {"wait": 15, "playback": True})
            if isinstance(response.get("play"), str):
                saved = pending.pop(response["play"], None)
                if saved and saved[0] > time.monotonic() and saved[1] == service.watch_generation:
                    service.play_video(saved[2], saved[3])
            job = response["job"]
            if job is None:
                continue
            result = {"id": job["id"], "ok": False, "audio_b64": "", "error": ""}
            try:
                if job.get("watch"):
                    generation, released = service.watch_turn(job.get("watchKey") or job["id"], job.get("continuation"))
                start = time.monotonic()
                opts = {"warm_only": True} if job.get("warmOnly") else {}
                speech = await service.synthesize(job["text"], emotion=job["emotion"], **opts)
                result["timing"] = {**service.watch_status()["last"],
                                    "workerMs": round((time.monotonic() - start) * 1000)}
                if speech.ok and len(speech.audio) <= MAX_TTS_AUDIO_BYTES:
                    result.update(ok=True, audio_b64=base64.b64encode(speech.audio).decode("ascii"))
                    if job.get("watch") and service.resident and generation == service.watch_generation:
                        if len(pending) >= 3:
                            pending.pop(next(iter(pending)))
                        pending[job["id"]] = (time.monotonic() + 20, generation, speech.audio, released)
                else:
                    result["error"] = speech.error or "本地语音超过 12 MiB"
            except Exception as exc:
                result["error"] = f"{type(exc).__name__}: {exc}"
            result["error"] = result["error"][:600]
            await asyncio.to_thread(client.post, "/worker/tts/result", result)
        except (OSError, ValueError, http.client.HTTPException) as exc:
            log.warning("外设语音请求失败 · %s", exc)
            if not isinstance(exc, WorkerHTTPError) or exc.status != 409:
                await asyncio.sleep(5)


def _startup_delay(directory: Path, interval: float) -> float:
    # Relaunching the desktop app repeatedly must not rotate a whole day of backups.
    try:
        latest = directory / "latest-mirror" / "mutsumi.db"
        age = time.time() - latest.stat().st_mtime
        # Windows file timestamps and wall clock can differ by a few milliseconds.
        if -1 <= age < interval and any(directory.glob("mutsumi-cloud-*.db")):
            return interval - max(0, age)
    except OSError:
        pass
    return 0.0


async def backup_loop(client: PinnedClient, directory: Path, interval: float, keep: int) -> None:
    if directory.is_dir():
        _recover_generation(directory.resolve())
    if delay := _startup_delay(directory, interval):
        log.info("已有近期镜像，%.0f 秒后继续备份", delay)
        await asyncio.sleep(delay)
    while True:
        try:
            backup = await asyncio.to_thread(download_verified_backup, client, directory, keep=keep)
            log.info("已保存云端备份 %s", backup)
        except (OSError, EOFError, ValueError, sqlite3.Error, http.client.HTTPException) as exc:
            log.warning("云端备份下载失败 · %s", exc)
            await asyncio.sleep(min(interval, 30))
        else:
            try:
                stats = await asyncio.to_thread(_mirror_latest_backup, client, backup)
                log.info("云端镜像共 %d 个文件，下载 %d 个，跳过 %d 个，清理 %d 个",
                         stats["total"], stats["downloaded"], stats["skipped"], stats.get("pruned", 0))
            except (OSError, EOFError, ValueError, sqlite3.Error, http.client.HTTPException) as exc:
                log.warning("云端镜像同步失败 · %s", exc)
            await asyncio.sleep(interval)


async def run_worker(client: PinnedClient, service: TTSService, directory: Path, interval: float, keep: int) -> None:
    try:
        async with asyncio.TaskGroup() as tasks:
            tasks.create_task(tts_loop(client, service))
            tasks.create_task(backup_loop(client, directory, interval, keep))
    finally:
        await service.shutdown()


def save_pairing(path: Path, settings: dict, client: PinnedClient) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".edge-worker-", delete=False, mode="w", encoding="utf-8") as file:
        temporary = Path(file.name)
    try:
        temporary.write_text(json.dumps(
            {**settings, "url": client.url, "pin": client.pin, "token": client.token}, ensure_ascii=False, indent=2,
        ) + "\n", encoding="utf-8")
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=Path(os.getenv("MUTSUMI_EDGE_CONFIG", str(DEFAULT_CONFIG))))
    parser.add_argument("--pair", help="后台生成的 worker 配对邀请")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    path = args.config.expanduser()
    if not __package__:
        sys.path.insert(0, str(PROJECT_ROOT))
    from app.bootstrap import load_runtime_settings
    from app.config import Settings
    from app.memory.db import Database
    from app.tts import TTSService

    try:
        config = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        if not isinstance(config, dict):
            raise ValueError("外设配置必须为 JSON 对象")

        def setting(key, default=""):
            return os.getenv(f"MUTSUMI_EDGE_{key.upper()}", config.get(key, default))

        directory = Path(setting("backup_dir", str(DEFAULT_BACKUP_DIR))).expanduser()
        interval, keep = float(setting("backup_interval_seconds", 3600)), int(setting("backup_keep", DEFAULT_BACKUP_KEEP))
        if not math.isfinite(interval) or interval <= 0 or keep < 1:
            raise ValueError("备份间隔必须为正数，保留份数必须至少为 1")
        if args.pair:
            client = PinnedClient.pair(args.pair, setting("name", platform.node() or "Local edge worker"))
            save_pairing(path, config, client)
            log.info("配对凭据已保存到 %s，请在云端后台批准该 worker", path)
        else:
            client = PinnedClient(setting("url"), setting("pin"), setting("token"))
            if not client.token:
                raise ValueError("需要先配对，或提供外设 token")

        settings = load_runtime_settings(Settings(_env_file=PROJECT_ROOT / ".env"))
        settings.remote_tts_enabled = False
        # TTSService uses the database for voice status. Keep worker state independent of the running bot.
        with closing(Database(Path(":memory:"))) as db:
            asyncio.run(run_worker(client, TTSService(db, settings), directory, interval, keep))
    except KeyboardInterrupt:
        return 0
    except (OSError, ValueError, http.client.HTTPException) as exc:
        log.error("%s", exc)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
