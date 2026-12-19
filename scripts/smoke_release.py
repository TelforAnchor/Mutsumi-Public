"""Test an installed Windows preview in two empty user directories."""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import math
import os
import re
import socket
import sqlite3
import struct
import subprocess
import sys
import threading
import time
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import mkdtemp
from zipfile import ZipFile

import httpx


def sample_wav() -> bytes:
    file = io.BytesIO()
    with wave.open(file, "wb") as session:
        session.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        session.writeframes(b"".join(
            struct.pack("<h", round(6000 * math.sin(i / 16000 * 400 * math.pi))) for i in range(16000)
        ))
    return file.getvalue()


class MockSpeech(BaseHTTPRequestHandler):
    def do_POST(self):
        data = self.rfile.read(int(self.headers["Content-Length"]))
        payload = json.loads(data)
        assert self.path == "/tts" and Path(payload["ref_audio_path"]).name == "sample.wav"
        assert payload["prompt_lang"] == "zh" and payload["prompt_text"] == "测试用参考音"
        audio = sample_wav()
        self.send_response(200)
        self.send_header("Content-Type", "audio/wav")
        self.send_header("Content-Length", str(len(audio)))
        self.end_headers()
        self.wfile.write(audio)


def request(client, path, data=None, status=200):
    response = client.get(path) if data is None else client.put(path, json=data)
    assert response.status_code == status, (path, response.status_code, response.text[:500])
    return response.json()


def check_install(root, user, preset):
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("MUTSUMI_", "PYTHONPATH"))}
    env.update(PYTHONIOENCODING="utf-8", PYTHONNOUSERSITE="1", MUTSUMI_FORCE_LOCAL="1")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    env["MUTSUMI_ADMIN_PORT"] = str(port)
    env["MUTSUMI_DATA_DIR"] = str(user)
    with (user.parent / f"{preset}-server.log").open("wb") as log, httpx.Client(
        base_url=f"http://127.0.0.1:{port}", trust_env=False, timeout=10
    ) as client:
        proc = subprocess.Popen([sys.executable, "-u", "scripts/start.py", "--no-browser"],
                                cwd=root, env=env, stdout=log, stderr=log, stdin=subprocess.DEVNULL)
        try:
            for _ in range(80):
                try:
                    if client.get("/").is_success:
                        break
                except httpx.TransportError:
                    pass
                assert proc.poll() is None, (preset, proc.returncode)
                time.sleep(0.25)
            else:
                raise AssertionError("Windows preview did not start.")
            assert request(client, "/api/config/opening")["status"] == "unbound"
            config = request(client, "/api/config")
            values = {f["key"]: f for group in config["sections"] for f in group["fields"]}
            assert not values["llm_chat_api_key"]["hasValue"]
            assert not values["tts_enabled"]["value"]
            assert values["ffmpeg_path"]["value"] == "ffmpeg"
            assert not request(client, "/api/desktop")["models"]
            assert request(client, "/api/journal/records?kind=screenshots")["items"] == []
            page = client.get("/").text
            js = client.get(re.search(r'src="(/assets/[^"]+\.js)"', page)[1]).text
            for label in ("你们怎么熟起来的", "自备模型", "试听已保存设置"):
                assert label in js
            assert request(client, "/api/config", {"values": {"allowed_users": "10000001"}})["ok"]
            assert request(client, "/api/config/opening")["status"] == "available"
            if preset == "custom":
                request(client, "/api/config/opening", {"preset": "custom"}, status=422)
                payload = {"preset": preset, "meeting": "在温室认识", "bond": "一起浇水", "affection": "喜欢陪彼此散步"}
            else:
                payload = {"preset": preset}
            assert request(client, "/api/config/opening", payload)["preset"] == preset
            request(client, "/api/config/opening", payload, status=409)
            if preset == "custom":
                model_dir = user / "custom-model"
                model_dir.mkdir()
                (model_dir / "example.moc3").write_bytes(b"TEST fixture - metadata scan only")
                (model_dir / "example.model3.json").write_text(
                    json.dumps({"FileReferences": {"Moc": "example.moc3"}}), encoding="utf-8"
                )
                status = request(client, "/api/desktop", {"values": {"models_dir": str(model_dir)}})
                assert status["models"][0]["id"] == "example" and not status["models"][0]["missing"]
                voice = user / "custom-voice"
                voice.mkdir()
                (voice / "sample.wav").write_bytes(sample_wav())
                (voice / "sample.json").write_text('{"text":"测试用参考音","language":"zh"}', encoding="utf-8")
                with ThreadingHTTPServer(("127.0.0.1", 0), MockSpeech) as speech:
                    worker = threading.Thread(target=speech.serve_forever, daemon=True)
                    worker.start()
                    try:
                        values = {"tts_ref_dir": str(voice), "tts_enabled": True, "tts_on_demand": False,
                                  "tts_api_url": f"http://127.0.0.1:{speech.server_port}"}
                        assert request(client, "/api/config", {"values": values})["ok"]
                        assert request(client, "/api/life/tts/setup")["sample"] == "sample.wav"
                        result = client.post("/api/life/tts/preview")
                        assert result.is_success and result.headers["content-type"] == "audio/wav", result.text[:250]
                        assert result.content[:4] == b"RIFF"
                    finally:
                        speech.shutdown()
            with sqlite3.connect(user / "mutsumi.db") as db:
                assert db.execute("SELECT count(*) FROM messages").fetchone()[0] == 0
                opening = db.execute("SELECT value FROM meta WHERE key LIKE 'relationship_opening:%'").fetchone()
                assert opening and json.loads(opening[0])["preset"] == preset
        finally:
            if proc.poll() is None:
                try:
                    client.post("/api/system/shutdown")
                    proc.wait(timeout=15)
                except (subprocess.TimeoutExpired, httpx.TransportError):
                    proc.terminate()
                    proc.wait(timeout=10)
    expected = "在温室认识" if preset == "custom" else "温室旁遇见"
    code = (
        "import sys; from app.bootstrap import load_runtime_settings; from app.services import build; "
        "context = build(load_runtime_settings()); "
        "assert context.access.owner().peer_id == 10000001; "
        "assert sys.argv[1] in context.memory.key_info(include_habits=False); "
        "assert context.memory.db.scalar('SELECT count(*) FROM messages') == 0"
    )
    output = subprocess.run([sys.executable, "-c", code, expected], cwd=root, env=env,
                            capture_output=True, text=True, encoding="utf-8", timeout=25)
    assert output.returncode == 0, output.stderr[-1200:]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    args = parser.parse_args()
    root = Path(mkdtemp(dir=args.archive.parent, prefix="verify-")).resolve()
    contents = root / "FreshExtract"
    with ZipFile(args.archive) as package:
        assert package.testzip() is None
        for name in package.namelist():
            assert not name.startswith(("data/", "assets/", ".git/", "var/", "tests/"))
            assert Path(name).suffix not in {".moc3", ".wav", ".webp", ".db", ".pth", ".ckpt", ".exe", ".dll"}
            assert name not in {".env", "app/tts_ref_prompts.json"}
        images = {name for name in package.namelist() if name.endswith(".png")}
        assert {"web/src/assets/green-pick.png", "web/src/assets/companion-app.png"} <= images
        assert all(name.startswith(("web/src/assets/", "app/admin/static/assets/")) for name in images)
        page = package.read("app/admin/static/index.html").decode("utf-8")
        for path in re.findall(r'["\x27](/assets/[^"\x27]+)', page):
            assert "app/admin/static" + path in package.namelist()
        package.extractall(contents)
    check_install(contents, root / "empty-preset-data", "greenhouse")
    check_install(contents, root / "empty-custom-data", "custom")
    report = {"archive_sha256": hashlib.sha256(args.archive.read_bytes()).hexdigest(),
              "python": sys.version, "virtual_environment": Path(sys.prefix).name,
              "checks": ["fresh ZIP contents", "start windows launcher", "save QQ + preset",
              "save QQ + custom opening", "restored relationship prompt after restart", "empty conversation history",
              "scan model metadata", "TTS preview using local mock server"]}
    (args.archive.parent / "clean-install-result.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
