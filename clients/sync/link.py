"""Pinned HTTPS pairing and companion sync transport."""
import base64
import datetime
import gzip
import hashlib
import hmac
import http.client
import ipaddress
import json
import math
import os
import posixpath
import re
import secrets
import shutil
import sqlite3
import ssl
import tempfile
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import ExitStack, closing, contextmanager
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path, PureWindowsPath
from urllib.parse import parse_qs, unquote, urlencode, urlsplit
from uuid import UUID

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from app.companion.quotes import normalize_quote
from app.companion.reading_records import ARTICLE_FILTER, normalize_reading_record
from app.private_owner import binding
from clients.sync.avatars import AVATAR_ROLES, avatar_path, avatar_versions, store_avatar
from clients.sync.bili import VideoBridge
from clients.sync.capture import MAX_BYTES as MAX_CAPTURE_BYTES
from clients.sync.capture import CaptureBridge
from clients.sync.control import Conflict, Control
from clients.sync.replica import clone_db, import_phone_history, manifest, stable

PAIR_HOST = re.compile(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?(?:\.[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?)*")
MAX_TTS_AUDIO_BYTES = 12 * 1024 * 1024
MAX_TTS_BASE64_BYTES = 4 * ((MAX_TTS_AUDIO_BYTES + 2) // 3)
MAX_MIRROR_FILE_BYTES = 32 * 1024**3
BACKUP_BLOCK = 1024**2
_EXPORT_SLOT = threading.BoundedSemaphore(1)
MAX_APK_BYTES = 128 * 1024 * 1024
MAX_APK_BASE64_BYTES = 4 * ((MAX_APK_BYTES + 2) // 3)
APK_CONTENT_TYPE = "application/vnd.android.package-archive"
CONSOLE_BLOCKED_PATHS = {"/api/system/shutdown", "/api/system/console"}
CONSOLE_REQUEST_HEADERS = {
    "accept", "accept-encoding", "content-type", "content-encoding", "range",
    "if-match", "if-none-match", "if-modified-since", "if-unmodified-since", "if-range",
}
HOP_BY_HOP_HEADERS = {
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
    "te", "trailer", "transfer-encoding", "upgrade",
}
MIRROR_DATA_FILES = ("owner-binding.json", "routine_schedule.json", "companion-stage.html")
MIRROR_DATA_DIRS = ("archives", "media", "stickers", "video")
MIRROR_PAIR_FILES = ("local.crt", "local.key", "control.db")
MIRROR_CONTROL_DB = "client-pair/control.db"
MIRROR_ROUTES = ("/worker/backup/manifest", "/worker/backup/file")
WORKER_ONLINE_SECONDS = 35.0
WORKER_METHODS = {
    "/worker/bili/poll": "POST",
    "/worker/bili/upload": "POST",
    "/worker/capture/poll": "POST",
    "/worker/capture/result": "POST",
    "/worker/asr/poll": "POST",
    "/worker/asr/result": "POST",
    "/worker/tts/poll": "POST",
    "/worker/tts/result": "POST",
    "/worker/backup/db": "GET",
    **dict.fromkeys(MIRROR_ROUTES, "GET"),
}


def _mirror_path_parts(relative: str) -> list[str]:
    parts = relative.split("/")
    if any(c in relative for c in ("\\", "\0", ":")) or any(
        part in ("", ".", "..") or part.lower().endswith(".part") for part in parts
    ) or (os.name == "nt" and any(
        part.endswith((" ", ".")) or PureWindowsPath(part).is_reserved() for part in parts
    )):
        raise FileNotFoundError(relative)
    if any(part.lower() in ("chunks", "logs") for part in parts[:-1]):
        raise FileNotFoundError(relative)
    return parts


def valid_pair_address(host):
    if not isinstance(host, str) or len(host) > 253 or not PAIR_HOST.fullmatch(host):
        return False
    if all(char in "0123456789." for char in host):
        try:
            return ipaddress.ip_address(host).version == 4
        except ValueError:
            return False
    return True


def check_event(event, *, completed=False):
    state=event.get("state")
    if state!="queued" and not (completed and state=="done"):
        raise ValueError("未知的事件状态")
    body=event["body"]
    ident=event["id"]
    if not isinstance(ident,str) or not isinstance(body,dict):
        raise ValueError("会话事件无效")
    outgoing=ident.startswith("reply-") and state=="done"
    if str(UUID(ident.removeprefix("reply-")))!=ident.removeprefix("reply-") or body.get("role")!=("assistant" if outgoing else "user"):
        raise ValueError("会话编号与来源不匹配")
    if "interaction" in body:
        from app.companion.encounter import KINDS
        if (not isinstance(body["interaction"], str) or body["interaction"] not in KINDS
                or outgoing or body.get("scene") != "together"
                or any(k in body for k in ("quote", "picture", "original", "media", "voice", "document"))):
            raise ValueError("现场操作只能在主世界单独发送")
    text = body.get("text")
    voice = body.get("voice")
    cue = body.get("cue")
    cue_action = cue.get("action") if isinstance(cue, dict) else None
    has_action = outgoing and isinstance(cue_action, str) and 0 < len(cue_action.strip()) <= 500
    has_audio = outgoing and isinstance(voice, str) and re.fullmatch(r"[a-fA-F0-9]{64}", voice)
    recorded = body.get("scene")
    if outgoing and recorded not in ("remote", "together"):
        recorded = body.get("presence")
    if (recorded not in ("remote", "together") or not isinstance(text, str)
            or len(text.strip()) > 100000 or not (text.strip() or body.get("picture") or has_audio or has_action)):
        raise ValueError("场景或正文无效")
    if type(body.get("at")) is not int or not 0<body["at"]<4102444800:
        raise ValueError("提交时间无效")
    if any(key in body and not isinstance(body[key], dict) for key in ("cue", "reaction")):
        raise ValueError("回复动作或表情无效")
    if "voice_text" in body and (not outgoing or not isinstance(body["voice_text"], str) or len(body["voice_text"]) > 100000):
        raise ValueError("语音文字无效")
    if "reading_id" in body and (not outgoing or type(body["reading_id"]) is not int or body["reading_id"] < 1):
        raise ValueError("阅读编号无效")
    if body.get("source") == "recurring_agreement":
        if (not outgoing or body.get("routine") not in ("greet", "bedtime")
                or not isinstance(body.get("routine_day"), str)
                or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", body["routine_day"])):
            raise ValueError("重复约定记录无效")
        datetime.date.fromisoformat(body["routine_day"])

def tls_identity(directory):
    cert, key = directory / "local.crt", directory / "local.key"
    if not cert.exists():
        secret = ec.generate_private_key(ec.SECP256R1())
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Mutsumi companion")])
        now = datetime.datetime.now(datetime.UTC)
        certificate = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
                       .public_key(secret.public_key()).serial_number(x509.random_serial_number())
                       .not_valid_before(now-datetime.timedelta(days=1))
                       .not_valid_after(now+datetime.timedelta(days=3650)).sign(secret, hashes.SHA256()))
        key.write_bytes(secret.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                             serialization.NoEncryption()))
        cert.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    fingerprint=x509.load_pem_x509_certificate(cert.read_bytes()).fingerprint(hashes.SHA256()).hex()
    ctx=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version=ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(cert,key)
    return ctx,fingerprint

@dataclass
class DeviceSnapshot:
    snapshot: dict
    proof: str
    chunks: set[str]


@dataclass
class TTSWorkerActivity:
    last_seen: float = -math.inf
    polls: int = 0
    playback: dict[str, float] = field(default_factory=dict)


@dataclass
class RemoteTTSJob:
    text: str
    emotion: str
    deadline: float
    worker: str | None = None
    result: tuple[bool, bytes, str] | None = None
    play: bool = False
    watch_key: str = ""
    continuation: bool = False
    warm_only: bool = False
    queued: float = field(default_factory=time.monotonic)
    timing: dict = field(default_factory=dict)


@dataclass
class BackupResponse:
    content: bytes
    headers: dict[str, str]


@dataclass
class BackupStream:
    file: object
    headers: dict[str, str]
    resources: ExitStack
    compress: bool = False


def _backup_headers(file, mime):
    size = os.fstat(file.fileno()).st_size
    digest = hashlib.file_digest(file, "sha256").hexdigest()
    file.seek(0)
    return {"Content-Type": mime, "X-Backup-Sha256": digest,
            "X-Backup-Raw-Bytes": str(size), "Cache-Control": "no-store"}


class WorkerMethodNotAllowed(Exception):
    pass


class _LinkServer(ThreadingHTTPServer):
    request_queue_size = 128
    allow_reuse_address = True
    daemon_threads = True
    block_on_close = False
    tls: ssl.SSLContext | None = None

    def process_request_thread(self, request, client_address):
        # Perform TLS handshake in the worker thread with a finite timeout so a stalled
        # mobile connection or scanner can never block the single accept() loop.
        if self.tls is not None:
            try:
                request.settimeout(15.0)
                request = self.tls.wrap_socket(request, server_side=True)
            except (ssl.SSLError, OSError):
                self.shutdown_request(request)
                return
        super().process_request_thread(request, client_address)


class Link:
    def __init__(
        self, directory, data, host="0.0.0.0", port=19471, *,
        handshake_timeout: float = 60.0, transfer_idle_timeout: float = 60.0,
        cloud_brain_mode: bool = False, admin_upstream: str = "", admin_token: str = "",
    ):
        self.directory=Path(directory)
        self.directory.mkdir(parents=True,exist_ok=True)
        self.data=Path(data)
        self.control=Control(self.directory/"control.db")
        self.chunks=self.directory/"chunks"
        self.lock=self.control.lock
        self.admin_upstream = admin_upstream
        self.admin_token = admin_token
        self.apk_dir = self.directory / "apk"
        self._apk_lock = threading.Lock()
        self._tts_condition = threading.Condition()
        self._tts_workers: dict[str, TTSWorkerActivity] = {}
        self._tts_jobs: dict[str, RemoteTTSJob] = {}
        from clients.sync.speech import SpeechBridge
        self.speech = SpeechBridge()
        self.capture = CaptureBridge()
        self.bili = VideoBridge()
        self._closed = False
        self.offer=None
        self.boot=secrets.token_hex(16)
        self.pending=None
        self.snapshot=None
        self.last_counts={}
        self.active_chunks=set()
        self.device_snapshots: dict[str, DeviceSnapshot] = {}
        self.snapshot_lock = threading.Lock()
        self.handshake_timeout = handshake_timeout
        self.transfer_idle_timeout = transfer_idle_timeout
        self.cloud_brain_mode = cloud_brain_mode
        self.runtime={}
        self.busy=lambda: False
        self.channel_enabled=lambda: True
        self.view=None
        self.open_chat=None
        self.voice_file=None
        self.moments_service = None
        self.moments_notice = lambda: None
        self.last_contact=0.0
        row = self.control.status()
        self.sync_started = time.monotonic() if row["owner"] == "pc" and row["phase"] != "ready" else 0.0
        self.transfer_progress = 0.0
        self.ack_epoch=-1
        self.cleaned_snapshot=""
        tls,self.pin=tls_identity(self.directory)
        self.http=_LinkServer((host,port),Handler)
        self.http.link=self
        self.http.tls=tls
        self.port=self.http.server_port
        self.worker=threading.Thread(target=self.http.serve_forever,daemon=True)
        self.worker.start()
    def close(self):
        self.bili.cancel(close=True)
        self.speech.close()
        self.capture.close()
        with self._tts_condition:
            self._closed = True
            self._tts_condition.notify_all()
        self.http.shutdown()
        self.http.server_close()
    def prune_expired_chunks(self):
        if self.cloud_brain_mode:
            self.prune_cloud_chunks()
            return
        with self.lock:
            if self.control.status()["phase"] != "ready":
                return
            path = self.directory/"manifest.json"
            if not path.is_file():
                return
            files = (self.snapshot or json.loads(path.read_text("utf8")))["files"]
            expired, retained = set(), set()
            now = time.time()
            for entry in files.values():
                parts = expired if entry.get("expires", float("inf")) <= now else retained
                parts.update(entry["parts"])
            for key in expired - retained:
                if re.fullmatch("[a-f0-9]{64}", key):
                    (self.chunks/key).unlink(missing_ok=True)
                    self.active_chunks.discard(key)
    @property
    def mode(self) -> str:
        return "cloud_brain" if self.cloud_brain_mode else "local"

    def invite(self, host, *, allow_additional: bool = False, role: str = "client"):
        if not valid_pair_address(host):
            raise ValueError("请输入 IP 地址或私网设备域名")
        if role not in ("client", "worker"):
            raise ValueError("设备角色无效")
        with self.lock:
            if not (allow_additional or self.cloud_brain_mode):
                with self.control.transaction() as db:
                    if db.execute("SELECT 1 FROM peers").fetchone():
                        return "mutsumi://reconnect?"+urlencode({"host":host,"port":self.port,"pin":self.pin})
            nonce=secrets.token_urlsafe(24)
            self.offer=(nonce,time.monotonic()+180,role)
            self.pending=None
            return "mutsumi://pair?"+urlencode({"host":host,"port":self.port,"pin":self.pin,"invite":nonce})
    def list_peers(self) -> list[dict]:
        with self.control.transaction() as db:
            return [dict(row) for row in db.execute(
                "SELECT device_id,name,role,created_at,last_seen FROM peers ORDER BY rowid"
            )]

    def revoke(self, device_id: str | None = None):
        with self.lock, self.control.transaction() as db:
            owner, phase = db.execute("SELECT owner,phase FROM control WHERE slot=1").fetchone()
            if (device_id is None or not self.cloud_brain_mode) and (owner != "pc" or phase != "ready"):
                raise Conflict("先完成同步并把总控交回电脑")
            if device_id is None:
                db.execute("DELETE FROM peers")
                self.device_snapshots.clear()
                self.offer = self.pending = None
            else:
                peer = db.execute("SELECT token FROM peers WHERE device_id=?", (device_id,)).fetchone()
                if peer is None:
                    raise Conflict("设备不存在")
                db.execute("DELETE FROM peers WHERE device_id=?", (device_id,))
                self.device_snapshots.pop(peer["token"], None)
            with self._tts_condition:
                if device_id is None:
                    self._tts_workers.clear()
                else:
                    self._tts_workers.pop(device_id, None)
                for job in self._tts_jobs.values():
                    if job.worker is not None and job.worker not in self._tts_workers and job.result is None:
                        job.result = (False, b"", "remote_tts_worker_revoked")
                self._tts_condition.notify_all()
        self.bili.cancel(device_id)
        self.speech.forget(device_id)
        self.capture.forget(device_id)

    def approve(self):
        with self.lock:
            if not self.pending or time.monotonic()>self.pending["until"]:
                raise Conflict("没有有效的配对请求")
            with self.control.transaction() as db:
                now = int(time.time())
                db.execute(
                    "INSERT INTO peers(token,name,device_id,role,created_at,last_seen) VALUES(?,?,?,?,?,?)",
                    (self.pending["hash"], self.pending["name"], secrets.token_hex(6), self.pending["role"], now, now),
                )
            self.pending=None
    def build_snapshot(self):
        value=manifest(self.data,self.chunks,self.runtime)
        self.snapshot=value
        path=self.directory/"manifest.json"
        tmp=path.with_suffix(".part")
        tmp.write_bytes(stable(value))
        tmp.replace(path)
        return value
    def begin(self, target, returned=(), *, reconcile=False):
        with self.lock:
            if self.cloud_brain_mode:
                if target == "phone":
                    raise Conflict("云端大脑模式下不会交出总控")
                raise Conflict("云端大脑模式下无需交接总控")
            row=self.control.status()
            if row["phase"] == "ready":
                self.sync_started = time.monotonic()
                self.transfer_progress = 0.0
            target=self.control.freeze(target)
            if self.busy():
                raise Conflict("正在等待在途任务完成")
            if returned and (row["owner"] == "phone" or reconcile):
                try:
                    self.merge_history(returned)
                except (ValueError, OSError, sqlite3.Error):
                    if row["owner"] == "pc" and row["phase"] == "ready":
                        self.cancel_handoff()
                    raise
            if row["phase"] == "sync" and not reconcile:
                target=row["target"]
                self.snapshot=json.loads((self.directory/"manifest.json").read_text("utf8"))
            else:
                self.build_snapshot()
            self.active_chunks={part for entry in self.snapshot["files"].values() for part in entry["parts"]}
            proof=self.control.begin(target,self.snapshot["id"],refresh_snapshot=reconcile)
            return {"proof":proof,"snapshot":self.snapshot,"target":target}

    def merge_history(self, history):
        with self.control.transaction() as db:
            for event in history:
                self.control.append_in(db, event["id"], event["body"], event["state"])
            completed = [event for event in history if event["state"] == "done"]
            import_phone_history(self.data, completed)

    def _clear_handoff(self):
        self.snapshot = None
        self.active_chunks.clear()
        self.sync_started = self.transfer_progress = 0.0

    def cancel_handoff(self) -> bool:
        with self.lock:
            if not self.control.cancel_pc_handoff():
                return False
            self._clear_handoff()
            return True

    def force_pc_takeover(self) -> dict:
        with self.lock:
            row = self.control.force_pc_takeover()
            self._clear_handoff()
            self.device_snapshots.clear()
            return row

    def _handoff_deadline(self, row):
        if self.transfer_progress and self.transfer_progress >= self.sync_started:
            return "transferring", self.transfer_progress, self.transfer_idle_timeout
        stage = "draining" if row["phase"] == "draining" else "awaiting_handshake"
        return stage, self.sync_started, self.handshake_timeout

    def handoff_info(self, now: float | None = None) -> dict:
        with self.lock:
            row = self.control.status()
            info = {key: row[key] for key in ("target", "owner", "phase")}
            if row["phase"] == "ready":
                return {**info, "stage": "idle", "remaining_seconds": 0, "timeout_seconds": int(self.handshake_timeout)}
            stage, started, timeout = self._handoff_deadline(row)
            now = time.monotonic() if now is None else now
            remaining = max(0, math.ceil(min(timeout, started + timeout - now)))
            return {**info, "stage": stage, "remaining_seconds": remaining, "timeout_seconds": int(timeout)}

    def recover_disconnected_follower(self, now: float | None = None) -> bool:
        with self.lock:
            row = self.control.status()
            if row["owner"] != "pc" or row["phase"] == "ready":
                return False
            _, started, timeout = self._handoff_deadline(row)
            now = time.monotonic() if now is None else now
            return now - started >= timeout and self.cancel_handoff()

    def authenticate_peer(self, token: str, *, touch: bool = True) -> tuple[str, str, str]:
        hashed = hashlib.sha256(token.encode()).hexdigest()
        if touch:
            with self.control.transaction() as db:
                peer = db.execute(
                    "UPDATE peers SET last_seen=? WHERE token=? RETURNING role, device_id",
                    (int(time.time()), hashed),
                ).fetchone()
        else:
            uri = self.control.file.resolve().as_uri() + "?mode=ro"
            with closing(sqlite3.connect(uri, uri=True)) as db:
                peer = db.execute("SELECT role, device_id FROM peers WHERE token=?", (hashed,)).fetchone()
        if peer is None:
            raise PermissionError("请在电脑点击允许配对")
        return hashed, peer[0], peer[1]

    def authenticate(self, token):
        return self._authenticate_and_touch(token)[0]

    def _authenticate_and_touch(self, token: str) -> tuple[str, str, str]:
        peer = self.authenticate_peer(token)
        if peer[1] == "client":
            with self.lock:
                self.last_contact = time.monotonic()
                self.recover_disconnected_follower(self.last_contact)
        return peer

    def submit_input(self, ident, body):
        from clients.sync.pictures import validate_pictures

        if not self.channel_enabled():
            raise Conflict("伴侣收发已关闭")
        check_event({"id": ident, "body": body, "state": "queued"})
        body = dict(body)
        if quote := normalize_quote(body.pop("quote", None)):
            body["quote"] = quote
        with self.control.transaction() as db:
            validate_pictures(self.data, body)
            self.control.append_in(db, ident, body, "queued")
        return {"ok": True}

    def search_messages(self, query: str, limit: int) -> dict:
        result = {"query": query, "items": [], "total": 0}
        path = self.data / "mutsumi.db"
        if not path.is_file():
            return result

        world = self.runtime.get("world") or "default"
        keyword = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        where = "FROM messages WHERE world_id=? AND role IN ('user','assistant') AND content LIKE ? ESCAPE '\\'"
        args = (world, f"%{keyword}%")
        uri = path.resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as db:
            db.execute("BEGIN")
            result["total"] = db.execute("SELECT count(*) " + where, args).fetchone()[0]
            rows = db.execute("SELECT id, role, content, iso, epoch " + where + " ORDER BY id DESC LIMIT ?",
                              (*args, limit))
            result["items"] = [
                {"id": ident, "role": role, "content": content, "iso": iso, "at": int(epoch)}
                for ident, role, content, iso, epoch in rows
            ]
        return result

    def readings(self, limit: int, *, reading_id: int | None = None, include_docs: bool = False) -> dict:
        path = self.data / "mutsumi.db"
        if not path.is_file() or (reading_id is not None and not 1 <= reading_id < 2**63):
            return {"items": []}
        where = "WHERE world_id=?"
        world = self.runtime.get("world")
        if not world:
            world = (binding(self.data) or {}).get("world_id", "default")
        args = [world]
        if not include_docs:
            where += f" AND {ARTICLE_FILTER}"
        if reading_id is not None:
            where += " AND id=?"
            args.append(reading_id)
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            db.row_factory = sqlite3.Row
            if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='companion_readings'").fetchone():
                return {"items": []}
            rows = db.execute(f"SELECT id,query,at,content FROM companion_readings {where} ORDER BY id DESC LIMIT ?",
                              (*args, max(1, min(50, limit))))
            return {"items": [normalize_reading_record(row) for row in rows]}

    def publish_apk(self, apk_bytes: bytes, *, version_code: int, version_name: str, notes: str = "") -> dict:
        if not 0 < len(apk_bytes) <= MAX_APK_BYTES or not apk_bytes.startswith(b"PK\x03\x04"):
            raise ValueError("APK 必须为 ZIP 格式且大小在 128 MiB 以内")
        if type(version_code) is not int or version_code < 1:
            raise ValueError("version_code 必须为正整数")
        if not isinstance(version_name, str) or not version_name.strip() or not isinstance(notes, str):
            raise ValueError("请提供有效的 version_name 和 notes")
        release = {
            "available": True, "version_code": version_code, "version_name": version_name.strip(),
            "sha256": hashlib.sha256(apk_bytes).hexdigest(), "size": len(apk_bytes),
            "notes": notes, "published_at": int(time.time()),
        }
        with self._apk_lock:
            self.apk_dir.mkdir(exist_ok=True)
            apk = self.apk_dir / "mutsumi-latest.apk"
            metadata = self.apk_dir / "release.json"
            staged = []
            try:
                for raw in (apk_bytes, stable(release)):
                    with tempfile.NamedTemporaryFile(dir=self.apk_dir, suffix=".part", delete=False) as file:
                        staged.append(Path(file.name))
                        file.write(raw)
                        file.flush()
                        os.fsync(file.fileno())
                # Treat metadata as the commit marker, including for same-size releases.
                metadata.unlink(missing_ok=True)
                staged[0].replace(apk)
                staged[1].replace(metadata)
            finally:
                for part in staged:
                    part.unlink(missing_ok=True)
            for path in self.apk_dir.iterdir():
                if path not in (apk, metadata) and (path.is_file() or path.is_symlink()):
                    path.unlink(missing_ok=True)
        return release

    def _read_app_release(self, apk: Path) -> dict:
        try:
            release = json.loads((self.apk_dir / "release.json").read_text("utf-8"))
            if (
                isinstance(release, dict) and release.get("available") is True
                and type(release.get("version_code")) is int and release["version_code"] >= 1
                and isinstance(release.get("version_name"), str) and release["version_name"].strip()
                and isinstance(release.get("sha256"), str) and re.fullmatch(r"[0-9a-f]{64}", release["sha256"])
                and type(release.get("size")) is int and 0 < release["size"] <= MAX_APK_BYTES
                and isinstance(release.get("notes"), str)
                and type(release.get("published_at")) is int and release["published_at"] > 0
                and apk.is_file() and apk.stat().st_size == release["size"]
            ):
                return release
        except (OSError, ValueError):
            pass
        return {"available": False}

    def app_release(self) -> dict:
        with self._apk_lock:
            return self._read_app_release(self.apk_dir / "mutsumi-latest.apk")

    def app_apk(self) -> BackupResponse:
        with self._apk_lock:
            apk = self.apk_dir / "mutsumi-latest.apk"
            release = self._read_app_release(apk)
            if not release["available"]:
                raise FileNotFoundError(apk)
            with apk.open("rb") as file:
                raw = file.read(release["size"] + 1)
        if len(raw) != release["size"] or hashlib.sha256(raw).hexdigest() != release["sha256"]:
            raise FileNotFoundError(apk)
        return BackupResponse(raw, {
            "Content-Type": APK_CONTENT_TYPE, "X-Apk-Sha256": release["sha256"], "Cache-Control": "no-store",
        })

    def worker_online(self, now: float | None = None) -> bool:
        with self._tts_condition:
            now = time.monotonic() if now is None else now
            active_workers = {
                job.worker
                for job in self._tts_jobs.values()
                if job.worker is not None and job.result is None and job.deadline > now
            }
            return not self._closed and any(
                worker.polls or device_id in active_workers or now - worker.last_seen < WORKER_ONLINE_SECONDS
                for device_id, worker in self._tts_workers.items()
            )

    def confirm_watch_voice(self, device_id, job_id):
        # A playback receipt expires quickly and cannot be claimed by another device.
        with self._tts_condition:
            worker = self._tts_workers.get(device_id)
            if worker and not self._closed:
                now = time.monotonic()
                worker.playback = {k: v for k, v in worker.playback.items() if v > now}
                worker.playback[job_id] = now + 12
                self._tts_condition.notify_all()

    def request_remote_tts(self, text: str, emotion: str = "calm", timeout: float = 20.0,
                           *, metrics=None, play=False, watch_key="", continuation=False, warm_only=False) -> tuple[bool, bytes, str]:
        with self._tts_condition:
            if not self.worker_online():
                return False, b"", "no_remote_tts_worker"
            job_id = secrets.token_hex(16)
            if warm_only and any(not j.result for j in self._tts_jobs.values()):
                return False, b"", "cold_text"
            job = RemoteTTSJob(text, emotion, time.monotonic() + timeout, play=play, warm_only=warm_only,
                               watch_key=watch_key, continuation=continuation)
            self._tts_jobs[job_id] = job
            self._tts_condition.notify_all()
            try:
                while job.result is None and not self._closed:
                    remaining = job.deadline - time.monotonic()
                    if remaining <= 0:
                        break
                    self._tts_condition.wait(remaining)
                if metrics is not None:
                    metrics.update(job.timing)
                    if job.play and job.worker and job.result and job.result[0]:
                        metrics["playback"] = (job.worker, job_id)
                if job.result is not None:
                    return job.result
                return False, b"", "remote_tts_closed" if self._closed else "remote_tts_timeout"
            finally:
                del self._tts_jobs[job_id]

    def _poll_tts(self, device_id: str, worker: TTSWorkerActivity, wait: float, *, playback=False) -> dict:
        deadline = time.monotonic() + wait
        with self._tts_condition:
            worker.last_seen = time.monotonic()
            worker.polls += 1
            try:
                while not self._closed:
                    if self._tts_workers.get(device_id) is not worker:
                        raise PermissionError("设备已解除配对")
                    now = time.monotonic()
                    while playback and worker.playback:
                        key = next(iter(worker.playback))
                        if worker.playback.pop(key) > now:
                            return {"job": None, "play": key}
                    for job_id, job in self._tts_jobs.items():
                        if job.worker is None and job.deadline > now:
                            job.worker = device_id
                            job.timing["queueMs"] = round((now - job.queued) * 1000)
                            return {"job": {"id": job_id, "text": job.text, "emotion": job.emotion,
                                            **({"warmOnly": True} if job.warm_only else {}),
                                            **({"watch": True, "watchKey": job.watch_key, "continuation": job.continuation}
                                               if playback and job.play else {})}}
                    if deadline <= now:
                        break
                    self._tts_condition.wait(deadline - now)
                return {"job": None}
            finally:
                worker.polls -= 1

    def _submit_tts(self, device_id: str, worker: TTSWorkerActivity, body: dict) -> dict:
        job_id, ok = body["id"], body["ok"]
        if not isinstance(job_id, str) or type(ok) is not bool:
            raise ValueError("语音任务编号或结果状态无效")
        if ok:
            encoded = body.get("audio_b64")
            if not isinstance(encoded, str) or len(encoded) > MAX_TTS_BASE64_BYTES:
                raise ValueError("语音数据无效或超过 12 MiB")
            audio = base64.b64decode(encoded, validate=True)
            if len(audio) > MAX_TTS_AUDIO_BYTES or audio[:4] != b"RIFF" or audio[8:12] != b"WAVE":
                raise ValueError("语音必须为不超过 12 MiB 的 RIFF/WAVE")
            result = (True, audio, "")
        else:
            error = body.get("error", "")
            if not isinstance(error, str):
                raise ValueError("语音错误信息无效")
            result = (False, b"", error[:600] or "remote_tts_failed")
        with self._tts_condition:
            if self._tts_workers.get(device_id) is not worker:
                raise PermissionError("设备已解除配对")
            now = time.monotonic()
            job = self._tts_jobs.get(job_id)
            if self._closed or job is None or job.worker != device_id or job.result is not None or job.deadline <= now:
                raise Conflict("语音任务不存在、已过期或不属于本设备")
            worker.last_seen = now
            timing = body.get("timing")
            if isinstance(timing, dict):
                for key in ("startupMs", "inferenceMs", "workerMs", "attempts"):
                    if type(timing.get(key)) is int and 0 <= timing[key] <= 600000:
                        job.timing[key] = timing[key]
                if "workerMs" in job.timing:
                    job.timing["bridgeMs"] = max(0, round((now - job.queued) * 1000) -
                                                  job.timing.get("queueMs", 0) - job.timing["workerMs"])
            job.result = result
            self._tts_condition.notify_all()
        return {"ok": True}

    def _export_backup(self) -> BackupStream:
        from app.memory.backup import reserve_snapshot_space

        source = self.data / "mutsumi.db"
        if not source.is_file():
            raise FileNotFoundError(source)
        with ExitStack() as resources:
            if not _EXPORT_SLOT.acquire(blocking=False):
                raise Conflict("数据库快照正在传输，稍后重试")
            resources.callback(_EXPORT_SLOT.release)
            scratch = resources.enter_context(tempfile.TemporaryDirectory())
            snapshot = Path(scratch) / source.name
            reserve_snapshot_space(source, Path(scratch))
            clone_db(source, snapshot)
            file = resources.enter_context(snapshot.open("rb"))
            headers = _backup_headers(file, "application/gzip")
            return BackupStream(file, headers, resources.pop_all(), compress=True)

    def _mirror_source(self, relative: str) -> Path:
        parts = _mirror_path_parts(relative)
        if len(parts) == 2 and parts[0] == "client-pair" and parts[1] in MIRROR_PAIR_FILES:
            root = self.directory.resolve()
            source = root / parts[1]
        elif relative in MIRROR_DATA_FILES or (len(parts) > 1 and parts[0] in MIRROR_DATA_DIRS):
            root = self.data.resolve()
            source = root.joinpath(*parts)
        else:
            raise FileNotFoundError(relative)
        resolved = source.resolve()
        # Reject aliases into other subtrees, including links to logs and pairing credentials.
        if not resolved.is_relative_to(root) or resolved != source:
            raise FileNotFoundError(relative)
        if not resolved.is_file():
            raise FileNotFoundError(source)
        return resolved

    @contextmanager
    def _mirror_snapshot(self, relative: str) -> Iterator[Path]:
        source = self._mirror_source(relative)
        if relative == MIRROR_CONTROL_DB:
            with tempfile.TemporaryDirectory() as scratch:
                from app.memory.backup import reserve_snapshot_space
                snapshot = Path(scratch) / source.name
                reserve_snapshot_space(source, Path(scratch))
                clone_db(source, snapshot)
                yield snapshot
        else:
            yield source

    def _mirror_paths(self) -> Iterator[str]:
        yield from MIRROR_DATA_FILES
        yield from (f"client-pair/{name}" for name in MIRROR_PAIR_FILES)
        root = self.data.resolve()

        def raise_scan_error(error):
            raise error

        for name in MIRROR_DATA_DIRS:
            subtree = root / name
            if subtree.resolve() != subtree or not subtree.is_dir():
                continue
            for directory, subdirs, files in os.walk(subtree, onerror=raise_scan_error):
                directory = Path(directory)
                subdirs[:] = [
                    child for child in subdirs
                    if not child.lower().endswith(".part") and child.lower() not in ("chunks", "logs")
                    and (directory / child).resolve() == directory / child
                ]
                yield from ((directory / name).relative_to(root).as_posix() for name in files)

    def _mirror_manifest(self) -> dict:
        files = []
        for relative in sorted(self._mirror_paths()):
            digest, size = hashlib.sha256(), 0
            try:
                with self._mirror_snapshot(relative) as source, source.open("rb") as file:
                    while block := file.read(1024 * 1024):
                        size += len(block)
                        if size > MAX_MIRROR_FILE_BYTES:
                            raise ValueError(f"镜像文件超过大小上限：{relative}")
                        digest.update(block)
            except FileNotFoundError:
                continue
            entry = {"path": relative, "size": size, "sha256": digest.hexdigest()}
            if relative == MIRROR_CONTROL_DB:
                entry["dynamic"] = True
            files.append(entry)
        return {"files": files}

    def _export_mirror_file(self, relative: str) -> BackupResponse | BackupStream:
        with ExitStack() as resources:
            source = resources.enter_context(self._mirror_snapshot(relative))
            file = resources.enter_context(source.open("rb"))
            size = os.fstat(file.fileno()).st_size
            if size > MAX_MIRROR_FILE_BYTES:
                raise ValueError("镜像文件超过大小上限")
            headers = _backup_headers(file, "application/octet-stream")
            if size > BACKUP_BLOCK:
                return BackupStream(file, headers, resources.pop_all())
            raw = file.read(size + 1)
            if len(raw) != size:
                raise ValueError("镜像文件大小在读取时发生变化")
            return BackupResponse(raw, headers)

    def dispatch_worker(self, path: str, token: str, method: str, read_body: Callable[[], object], query: str = ""):
        if path in MIRROR_ROUTES:
            _, role, _ = self.authenticate_peer(token, touch=False)
            if role != "worker":
                raise PermissionError("仅限本地外设桥接节点访问")
            if method != WORKER_METHODS[path]:
                raise WorkerMethodNotAllowed
            if path == "/worker/backup/manifest":
                return self._mirror_manifest()
            paths = parse_qs(query, keep_blank_values=True).get("path", [])
            if len(paths) != 1:
                raise PermissionError("请提供唯一的镜像文件路径")
            return self._export_mirror_file(paths[0])
        with self.lock:
            _, role, device_id = self.authenticate_peer(token)
            if role != "worker":
                raise PermissionError("仅限本地外设桥接节点访问")
            if path not in WORKER_METHODS:
                raise FileNotFoundError(path)
            if method != WORKER_METHODS[path]:
                raise WorkerMethodNotAllowed
            if path.startswith("/worker/tts/"):
                with self._tts_condition:
                    worker = self._tts_workers.setdefault(device_id, TTSWorkerActivity())
        if path == "/worker/backup/db":
            return self._export_backup()
        body = read_body()
        if not isinstance(body, dict):
            raise ValueError("外设请求必须为 JSON 对象")
        if path == "/worker/bili/poll":
            return self.bili.poll(device_id, body)
        if path == "/worker/bili/upload":
            return self.bili.upload(device_id, body)
        if path == "/worker/asr/poll":
            return self.speech.poll(device_id, body)
        if path == "/worker/asr/result":
            return self.speech.result(device_id, body)
        if path == "/worker/capture/poll":
            return self.capture.poll(device_id, body)
        if path == "/worker/capture/result":
            return self.capture.result(device_id, body)
        if path == "/worker/tts/poll":
            wait = float(body.get("wait", 15))
            if math.isnan(wait):
                raise ValueError("等待时间无效")
            return self._poll_tts(device_id, worker, max(0.0, min(25.0, wait)),
                                  playback=body.get("playback") is True)
        return self._submit_tts(device_id, worker, body)

    def read_history(self, body, *, completed=False):
        history = body.get("events", [])
        if not isinstance(history, list) or len(history) > 50000:
            raise ValueError("事件清单无效")
        from clients.sync.pictures import validate_pictures

        for event in history:
            check_event(event, completed=completed)
            validate_pictures(self.data, event["body"])
        return history

    def check_history_epoch(self, status, body, history):
        if not any(event["state"] == "done" for event in history):
            return False
        epoch = body.get("epoch")
        if status["owner"] == "phone" and epoch == status["epoch"]:
            return False
        cutoff = status["reconcile_from_epoch"]
        if (status["owner"] == "pc" and type(epoch) is int and 0 <= epoch < status["epoch"]
                and (self.cloud_brain_mode or (cutoff is not None and epoch <= cutoff))):
            return True
        raise Conflict("手机的交接版本不匹配，保留本地记录等待核对")

    def cloud_sync(self, body, token):
        # SQLite creates a consistent backup while the hosted channels keep their write authority.
        with self.snapshot_lock:
            with self.lock:
                peer = self.authenticate(token)
                history = self.read_history(body, completed=True)
                status = self.control.status()
                self.check_history_epoch(status, body, history)
                if status["owner"] != "pc" or status["phase"] != "ready":
                    raise Conflict("云端大脑尚未取得总控")
                if history:
                    self.merge_history(history)
            snapshot = manifest(self.data, self.chunks, self.runtime)
            chunks = {part for entry in snapshot["files"].values() for part in entry["parts"]}
            proof = secrets.token_hex(24)
            with self.lock, self.control.transaction() as db:
                if not db.execute("SELECT 1 FROM peers WHERE token=?", (peer,)).fetchone():
                    raise PermissionError("设备已解除配对")
                if db.execute("SELECT epoch FROM control WHERE slot=1").fetchone()[0] != status["epoch"]:
                    raise Conflict("交接已经变化")
                self.device_snapshots[peer] = DeviceSnapshot(snapshot, proof, chunks)
            return {"proof": proof, "snapshot": snapshot, "target": "pc"}

    def prune_cloud_chunks(self):
        if not self.snapshot_lock.acquire(blocking=False):
            return
        try:
            if not self.chunks.is_dir():
                return
            with self.lock:
                now = time.time()
                retained = {
                    part for job in self.device_snapshots.values() for entry in job.snapshot["files"].values()
                    if entry.get("expires", math.inf) > now for part in entry["parts"]
                }
                for job in self.device_snapshots.values():
                    job.chunks.intersection_update(retained)
            for path in self.chunks.iterdir():
                if re.fullmatch("[a-f0-9]{64}", path.name) and path.name not in retained:
                    path.unlink(missing_ok=True)
        finally:
            self.snapshot_lock.release()

    def dispatch(self,path,body,token,query):
        if path == "/sync" and self.cloud_brain_mode:
            return self.cloud_sync(body, token)
        # Media I/O must not hold up the shared status, input and event feeds.
        if path == "/input":
            self.authenticate(token)
            return self.submit_input(body["id"], body["body"])
        if path == "/documents":
            from app.companion.document_study import submit_document
            self.authenticate(token)
            return submit_document(self, body)
        if path == "/pictures":
            from clients.sync.pictures import store_picture
            self.authenticate(token)
            if not self.channel_enabled():
                raise Conflict("伴侣收发已关闭")
            return {"picture": store_picture(self.data, body["data"])}
        if path.startswith("/pictures/"):
            from clients.sync.pictures import picture_path
            self.authenticate(token)
            return picture_path(self.data, path.removeprefix("/pictures/")).read_bytes()
        if path.startswith("/voice/") and self.voice_file:
            self.authenticate(token)
            file = self.voice_file(path.removeprefix("/voice/"))
            if file is None:
                raise FileNotFoundError()
            return file.read_bytes()
        if path == "/status":
            with self.lock:
                peer, role, _ = self._authenticate_and_touch(token)
                device_snapshot = self.device_snapshots.get(peer)
                row = self.control.status()
                result = {k: row[k] for k in ("owner", "epoch", "phase", "target", "snapshot")}
                if device_snapshot:
                    result["snapshot"] = device_snapshot.snapshot["id"]
                result.update(boot=self.boot, mode=self.mode, sync_required=not self.cloud_brain_mode,
                              avatars=avatar_versions(self.data))
            # Never hold link.lock while querying mutsumi.db (prevents AB-BA deadlock with db.write).
            if role == "client" and self.moments_service:
                result["timezone"] = self.moments_service.settings.timezone
            if role == "client" and self.view:
                current = (self.view() or {}).get("current") or {}
                presence = current.get("presence") or current.get("scene")
                if presence in ("remote", "together"):
                    result["presence"] = presence
                    result["outward"] = current.get("outward") or ""
                    result["proximity"] = current.get("proximity") or ""
            if role == "client" and (notice := self.moments_notice()):
                result["moments_notice"] = notice
            return result
        with self.lock:
            if path=="/pair":
                if not self.offer or self.offer[1]<time.monotonic() or not hmac.compare_digest(self.offer[0],str(body.get("invite",""))):
                    raise Conflict("邀请已过期或已使用，请在电脑重新生成")
                role = self.offer[2]
                self.offer=None
                value=secrets.token_urlsafe(40)
                self.pending={"name":str(body.get("name","Android"))[:80],"hash":hashlib.sha256(value.encode()).hexdigest(),"until":time.monotonic()+180,"role":role}
                return {"token":value}
            peer, role, _ = self._authenticate_and_touch(token)
            device_snapshot = self.device_snapshots.get(peer)
            if path=="/open":
                if not self.open_chat:
                    raise Conflict("伴侣聊天服务尚未就绪")
                return self.open_chat(body.get("scene", "remote"))
            if path=="/life" and self.view is not None:
                return self.view()
            if path=="/ack":
                row=self.control.status()
                if row["phase"]!="ready" or row["epoch"]!=body.get("epoch"):
                    raise Conflict("交接已经变化")
                self.ack_epoch=row["epoch"]
                if self.cloud_brain_mode:
                    self.device_snapshots.pop(peer, None)
                    return {"ok":True}
                if self.snapshot and self.cleaned_snapshot!=self.snapshot["id"]:
                    for path in self.chunks.iterdir():
                        if re.fullmatch("[a-f0-9]{64}",path.name) and path.name not in self.active_chunks:
                            path.unlink(missing_ok=True)
                    self.cleaned_snapshot=self.snapshot["id"]
                return {"ok":True}
            if path=="/sync":
                history = self.read_history(body, completed=True)
                reconcile = self.check_history_epoch(self.control.status(), body, history)
                return self.begin("pc", history, reconcile=reconcile)
            if path=="/commit":
                history = self.read_history(body)
                if self.cloud_brain_mode:
                    if not device_snapshot or (body["proof"], body["id"]) != (device_snapshot.proof, device_snapshot.snapshot["id"]):
                        raise Conflict("凭据或快照版本不符")
                    if history:
                        self.merge_history(history)
                    epoch = self.control.status()["epoch"]
                else:
                    epoch = self.control.complete(body["proof"], body["id"], history)
                self.transfer_progress = time.monotonic()
                self.last_counts={key:value for key,value in body.get("counts",{}).items() if key in ("episodes","messages","evidence") and type(value) is int}
                return {"epoch":epoch,"owner":self.control.status()["owner"]}
            if path=="/events":
                return {"events":self.control.feed(int(query.get("after",["0"])[0]))}
            if path.startswith("/chunks/") and re.fullmatch("[0-9a-f]{64}",path[8:]):
                chunks = self.active_chunks if not self.cloud_brain_mode else device_snapshot.chunks if device_snapshot else ()
                if path[8:] not in chunks:
                    raise FileNotFoundError()
                value = (self.chunks/path[8:]).read_bytes()
                self.transfer_progress = time.monotonic()
                return value
            raise FileNotFoundError()

class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args):
        pass
    def do_POST(self):
        self.serve()
    def do_GET(self):
        self.serve()

    do_PUT = do_PATCH = do_DELETE = do_HEAD = do_OPTIONS = do_GET

    def require_client(self, authorization: str, token: str) -> None:
        try:
            if token == authorization or not token:
                raise PermissionError("请提供配对设备凭据")
            _, role, _ = self.server.link.authenticate_peer(token, touch=False)
            if role != "client":
                raise PermissionError("仅限已配对的伴侣设备访问")
        except PermissionError:
            # Closing with an unread TLS body can reset the connection before the peer sees the 403.
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if 0 < length <= 64 * 1024:
                    self.connection.settimeout(0.5)
                    self.rfile.read(length)
            except (OSError, ValueError):
                pass
            finally:
                self.connection.settimeout(30)
            raise

    def feedback_response(self, query: dict[str, list[str]]) -> dict:
        from app.memory.feedback import DEFECT_TAGS, FeedbackStore

        # HostedChannels binds the live memory database and world via MomentsService.
        # Never acquire link.lock across these reads/writes (R40.1 lock ordering).
        link = self.server.link
        service = link.moments_service
        if service is None:
            raise Conflict("反馈服务尚未就绪")
        store = FeedbackStore(service.db, service.world_id)
        fields = ("message_key", "message_id", "rating", "defect_tags", "ideal_rewrite", "note")
        if self.command == "GET":
            # Return only editable fields, never the training context or raw transcript.
            rows = store.db.query(
                "SELECT message_key,message_id,rating,defect_tags_json,ideal_rewrite,note "
                "FROM persona_feedback WHERE world_id=? AND message_key LIKE 'ev:%' "
                "ORDER BY updated_at DESC,id DESC LIMIT 350",
                (store.world_id,),
            )
            items = []
            for row in rows:
                item = dict(row)
                item["defect_tags"] = json.loads(item.pop("defect_tags_json"))
                items.append(item)
            return {"items": items}
        if self.command not in ("POST", "DELETE"):
            raise WorkerMethodNotAllowed

        body = self.read_body("/feedback") if self.command == "POST" else {}
        if not isinstance(body, dict):
            raise ValueError("反馈格式无效")
        event_id = body.get("event_id") if self.command == "POST" else query.get("event_id", [""])[0]
        if not isinstance(event_id, str) or not event_id.strip() or len(event_id) > 237:
            raise ValueError("消息编号无效")
        key = "ev:" + event_id
        if self.command == "DELETE":
            if not store.delete(key):
                raise FileNotFoundError
            return {"ok": True}

        tags = body.get("defect_tags", [])
        rewrite = body.get("ideal_rewrite", "")
        note = body.get("note")
        allowed = dict(DEFECT_TAGS)
        if (not isinstance(tags, list) or any(not isinstance(tag, str) or tag not in allowed for tag in tags)
                or not isinstance(rewrite, str) or len(rewrite) > 8000
                or (note is not None and (not isinstance(note, str) or len(note) > 4000))):
            raise ValueError("反馈标签或补充内容无效")

        # Use the server event as the source of speech and scene, just like Web's ev: key.
        uri = link.control.file.resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as db:
            row = db.execute("SELECT body FROM events WHERE id=? AND state='done'", (event_id,)).fetchone()
        if not row or (event := json.loads(row[0])).get("role") != "assistant":
            raise FileNotFoundError
        with store.db.write():
            item = store.upsert(
                message_key=key, event_id=event_id, rating=body.get("rating"),
                assistant_text=event.get("text", ""), scene=event.get("scene") or event.get("presence"),
                defect_tags=tags, ideal_rewrite=rewrite, note=note,
            )
        return {"ok": True, "item": {field: item[field] for field in fields}}

    def moments_response(self, path: str, query: dict[str, list[str]]) -> dict:
        service = self.server.link.moments_service
        if service is None:
            raise Conflict("空间动态服务尚未就绪")
        if path == "/moments":
            if self.command == "GET":
                items = service.list_posts(
                    limit=int(query.get("limit", ["30"])[0]), before_id=int(query.get("before_id", ["0"])[0]),
                )
                return {"items": items, "notice": service.latest_notice()}
            if self.command == "POST":
                body = self.read_body(path)
                if not isinstance(body, dict):
                    raise ValueError("动态内容格式无效")
                return {"post": service.create_user_post(
                    text=body.get("text", ""), images=body.get("images", ()),
                    images_data=body.get("images_data", ()), location=body.get("location", ""),
                    request_id=body.get("request_id"),
                )}
            raise WorkerMethodNotAllowed
        if match := re.fullmatch(r"/moments/(?:comments/)?([1-9][0-9]*)", path):
            if self.command != "DELETE":
                raise WorkerMethodNotAllowed
            delete = service.delete_comment if path.startswith("/moments/comments/") else service.delete_post
            if not delete(int(match[1])):
                raise FileNotFoundError
            return {"ok": True}
        if match := re.fullmatch(r"/moments/([1-9][0-9]*)/(like|comments)", path):
            if self.command != "POST":
                raise WorkerMethodNotAllowed
            post_id = int(match[1])
            if match[2] == "like":
                return {"post": service.toggle_like(post_id)}
            body = self.read_body(path)
            if not isinstance(body, dict):
                raise ValueError("评论内容格式无效")
            return service.add_comment(post_id, "user", body.get("text", ""), body.get("reply_to_id"),
                                       request_id=body.get("request_id"))
        raise FileNotFoundError

    def avatar_response(self, path: str):
        data = self.server.link.data
        if path == "/avatars" and self.command == "GET":
            return {"avatars": avatar_versions(data)}
        role = path.removeprefix("/avatars/")
        if path == "/avatars" or self.command not in {"GET", "POST"}:
            raise WorkerMethodNotAllowed
        if role not in AVATAR_ROLES:
            raise FileNotFoundError
        if self.command == "POST":
            return {"ok": True, "avatars": store_avatar(data, role, self.read_body(path)["data"])}
        file = avatar_path(data, role)
        if file is None:
            raise FileNotFoundError
        return BackupResponse(file.read_bytes(), {"Content-Type": "image/png", "Cache-Control": "private, no-store"})

    def serve_stage(self, *, metadata: bool) -> None:
        stage = self.server.link.data / "companion-stage.html"
        try:
            if not stage.is_file():
                raise FileNotFoundError
            file = stage.open("rb")
        except (FileNotFoundError, IsADirectoryError):
            if metadata:
                self.write_response(200, {"available": False})
            else:
                self.write_response(404, {"error": "主世界模型尚未准备"})
            return
        with file:
            stat = os.fstat(file.fileno())
            if metadata:
                digest = hashlib.file_digest(file, "sha256").hexdigest()
                self.write_response(200, {"available": True, "sha256": digest,
                                          "size": stat.st_size, "mtime": int(stat.st_mtime)})
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(stat.st_size))
            self.end_headers()
            try:
                shutil.copyfileobj(file, self.wfile, length=64 * 1024)
            except OSError:
                self.close_connection = True

    def search_messages(self, query: dict[str, list[str]]) -> None:
        keyword = (query.get("q") or [""])[0].strip()
        if not keyword or len(keyword) > 120:
            self.write_response(400, {"error": "请输入搜索关键词"})
            return
        try:
            limit = int(query.get("limit", ["50"])[0])
        except ValueError:
            limit = 50
        self.write_response(200, self.server.link.search_messages(keyword, max(1, min(100, limit))))

    def console_body(self, length: int) -> Iterator[bytes]:
        while length:
            block = self.rfile.read(min(length, 64 * 1024))
            if not block:
                raise ConnectionError("控制台请求体未传完")
            length -= len(block)
            yield block

    def proxy_console(self, path: str, query: str) -> None:
        decoded = unquote(path).replace("\\", "/")
        normalized = posixpath.normpath("/" + decoded.lstrip("/"))
        if normalized in CONSOLE_BLOCKED_PATHS:
            raise PermissionError("手机端不允许关闭云端大脑")

        link = self.server.link
        if not link.admin_upstream:
            self.write_response(503, {"error": "云端控制台未配置"})
            return
        upstream = urlsplit(link.admin_upstream)
        if (
            upstream.scheme not in {"http", "https"} or upstream.hostname not in {"127.0.0.1", "localhost", "::1"}
            or upstream.username is not None or upstream.path not in {"", "/"} or upstream.query or upstream.fragment
        ):
            self.write_response(503, {"error": "云端控制台地址必须为本机回环地址"})
            return
        secure = upstream.scheme == "https"
        port = upstream.port or (443 if secure else 80)
        host = f"127.0.0.1:{port}"
        headers = {name: value for name, value in self.headers.items() if name.lower() in CONSOLE_REQUEST_HEADERS}
        headers["Host"] = host
        if link.admin_token:
            headers["X-Admin-Token"] = link.admin_token
        if (origin := self.headers.get("Origin")) and self.command not in {"GET", "HEAD"}:
            source = urlsplit(origin)
            if source.scheme != "https" or source.netloc.lower() != self.headers.get("Host", "").lower():
                raise PermissionError("控制台写入请求必须来自同源")
            headers["Origin"] = f"{upstream.scheme}://{host}"

        lengths = self.headers.get_all("Content-Length", [])
        if self.headers.get("Transfer-Encoding") is not None or len(lengths) > 1:
            self.write_response(400, {"error": "控制台请求应使用单一 Content-Length"})
            return
        length = int(lengths[0]) if lengths else 0
        if not 0 <= length <= MAX_APK_BASE64_BYTES + 1024 * 1024:
            self.write_response(413, {"error": "控制台请求体超过大小限制"})
            return
        if lengths:
            headers["Content-Length"] = str(length)
        target = path + (f"?{query}" if query else "")
        connection_type = http.client.HTTPSConnection if secure else http.client.HTTPConnection
        with closing(connection_type(upstream.hostname, port, timeout=105 if normalized == "/api/clients/voice-input" else 30)) as conn:
            try:
                conn.request(self.command, target, body=self.console_body(length) if length else None, headers=headers)
                response = conn.getresponse()
            except (OSError, http.client.HTTPException):
                self.write_response(502, {"error": "云端控制台暂时无法连接"})
                return
            with response:
                hop = {name.strip().lower() for name in response.getheader("Connection", "").split(",")}
                self.send_response(response.status)
                for name, value in response.getheaders():
                    key = name.lower()
                    if key in HOP_BY_HOP_HEADERS or key in hop or key in {"date", "server"}:
                        continue
                    if key == "content-length" and response.chunked:
                        continue
                    self.send_header(name, value)
                self.end_headers()
                if self.command != "HEAD":
                    # Once upstream headers have been sent, terminate a broken transfer at the socket.
                    try:
                        shutil.copyfileobj(response, self.wfile, length=64 * 1024)
                    except (OSError, http.client.HTTPException):
                        self.close_connection = True

    def read_body(self, path: str):
        length = int(self.headers.get("Content-Length", "0"))
        cap = {
            "/feedback": 128 * 1024,
            "/documents": 23 * 1024 * 1024,
            "/worker/bili/poll": 4096,
            "/worker/bili/upload": 3 * 1024**2,
            "/worker/capture/poll": 4096,
            "/worker/capture/result": MAX_CAPTURE_BYTES * 4 // 3 + 4096,
            "/worker/asr/poll": 4096,
            "/worker/asr/result": 32768,
            "/worker/tts/poll": 4096,
            "/worker/tts/result": MAX_TTS_BASE64_BYTES + 4096,
        }.get(path, 16 * 1024 * 1024)
        if path == "/moments":
            from app.companion.moments import MAX_IMAGES
            from app.vision.recognize import MAX_IMAGE_BYTES

            cap = MAX_IMAGES * 4 * ((MAX_IMAGE_BYTES + 2) // 3) + 64 * 1024
        elif path.startswith("/moments/"):
            cap = 16 * 1024
        if not 0 <= length <= cap:
            raise ValueError("数据过大")
        return json.loads(self.rfile.read(length)) if length else {}

    def serve(self):
        try:
            self.connection.settimeout(30)
            url = urlsplit(self.path)
            authorization = self.headers.get("Authorization", "")
            token = authorization.removeprefix("Bearer ")
            if url.path == "/console" or url.path.startswith("/console/"):
                self.require_client(authorization, token)
                self.proxy_console(url.path.removeprefix("/console") or "/", url.query)
                return
            if url.path in ("/stage/meta", "/stage", "/messages/search"):
                self.require_client(authorization, token)
                if self.command != "GET":
                    raise WorkerMethodNotAllowed
                if url.path == "/messages/search":
                    self.search_messages(parse_qs(url.query, keep_blank_values=True))
                else:
                    self.serve_stage(metadata=url.path == "/stage/meta")
                return
            if url.path in ("/app/version", "/app/apk"):
                self.require_client(authorization, token)
                if self.command != "GET":
                    raise WorkerMethodNotAllowed
                link = self.server.link
                value = link.app_release() if url.path == "/app/version" else link.app_apk()
            elif url.path == "/avatars" or url.path.startswith("/avatars/"):
                self.require_client(authorization, token)
                value = self.avatar_response(url.path)
            elif url.path == "/feedback":
                self.require_client(authorization, token)
                value = self.feedback_response(parse_qs(url.query))
            elif url.path == "/my-stickers" or url.path.startswith("/my-stickers/"):
                self.require_client(authorization, token)
                from app.companion.user_stickers import picker
                service = self.server.link.moments_service
                if not service:
                    raise FileNotFoundError
                data = self.read_body(url.path).get("data") if self.command == "POST" else None
                value = picker(service.ctx, self.command, url.path.removeprefix("/my-stickers").lstrip("/"),
                               data, parse_qs(url.query).get("thumb") == ["1"])
            elif url.path == "/moments" or url.path.startswith("/moments/"):
                self.require_client(authorization, token)
                value = self.moments_response(url.path, parse_qs(url.query))
            elif url.path == "/readings":
                self.require_client(authorization, token)
                if self.command != "GET":
                    raise WorkerMethodNotAllowed
                query = parse_qs(url.query)
                try:
                    limit = int(query.get("limit", ["20"])[0])
                except ValueError:
                    limit = 20
                reading_id = int(query["id"][0]) if "id" in query else None
                value = self.server.link.readings(limit, reading_id=reading_id,
                                                  include_docs=query.get("include_docs") == ["1"])
            elif url.path.startswith("/worker/"):
                if token == authorization or not token:
                    raise PermissionError("请提供外设桥接节点凭据")
                value = self.server.link.dispatch_worker(
                    url.path, token, self.command, lambda: self.read_body(url.path), url.query,
                )
            else:
                if self.command not in {"GET", "POST"}:
                    raise WorkerMethodNotAllowed
                if self.command=="GET" and url.path not in ("/status","/events","/life") and not url.path.startswith(("/chunks/","/pictures/","/voice/")):
                    self.send_error(405)
                    return
                value = self.server.link.dispatch(url.path, self.read_body(url.path), token, parse_qs(url.query))
            status=200
        except PermissionError as exc:
            status,value=403,{"error":str(exc)}
        except FileNotFoundError:
            status,value=404,{"error":"未找到资源"}
        except WorkerMethodNotAllowed:
            status,value=405,{"error":"请求方法不支持"}
        except Conflict as exc:
            status,value=409,{"error":str(exc)}
        except (ValueError,KeyError,TypeError,OverflowError,sqlite3.IntegrityError) as exc:
            status,value=409,{"error":str(exc)}
            if url.path in {"/input", "/pictures"}:
                value["code"] = "invalid_input"
        except Exception:
            status,value=500,{"error":"本机服务暂时不可用"}
        self.write_response(status, value)

    def write_response(self, status, value):
        if isinstance(value, BackupStream):
            # gzip output length is unknown. Close-delimited HTTP works with old workers.
            with value.resources:
                self.close_connection = True
                self.send_response(status)
                for name, header in value.headers.items():
                    self.send_header(name, header)
                self.send_header("Connection", "close")
                if not value.compress:
                    self.send_header("Content-Length", value.headers["X-Backup-Raw-Bytes"])
                self.end_headers()
                if self.command != "HEAD":
                    with ExitStack() as output:
                        target = self.wfile
                        if value.compress:
                            target = output.enter_context(gzip.GzipFile(
                                fileobj=self.wfile, mode="wb", compresslevel=3, mtime=0))
                        shutil.copyfileobj(value.file, target, length=BACKUP_BLOCK)
            return
        if isinstance(value, BackupResponse):
            raw, headers = value.content, value.headers
        elif isinstance(value, bytes):
            raw, headers = value, {"Content-Type": "application/octet-stream"}
        else:
            raw, headers = stable(value), {"Content-Type": "application/json; charset=utf-8"}
        self.send_response(status)
        for name, header in headers.items():
            self.send_header(name, header)
        self.send_header("Content-Length",str(len(raw)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(raw)
