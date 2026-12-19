"""Run the production Android synchronization client against an isolated host."""
import json
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep

from app.memory.db import Database
from clients.sync.link import Link


def wait_for(condition, process, seconds=40):
    deadline = monotonic() + seconds
    while monotonic() < deadline and process.poll() is None:
        if condition():
            return
        sleep(.15)
    raise RuntimeError("手机没有完成当前交接步骤")


def verify(adb, serial, work):
    with TemporaryDirectory(dir=work) as path:
        root = Path(path)
        data = root / "data"
        data.mkdir()
        (data / "owner-binding.json").write_text(
            json.dumps({"world_id": "default", "peer_id": 1}), encoding="utf8"
        )
        Database(data / "mutsumi.db").close()
        pc = Link(root / "coordinator", data, "127.0.0.1", 0)
        prefix = [str(adb), "-s", serial]
        port = f"tcp:{pc.port}"
        process = None
        try:
            subprocess.run([*prefix, "reverse", port, port], check=True)
            invitation = pc.invite("127.0.0.1")
            process = subprocess.Popen([*prefix, "shell", "am", "instrument", "-w", "-e", "handoff",
                                        f"'{invitation}'", "app.mutsumi.community.qa/app.mutsumi.community.DeviceChecks"],
                                       stdout=subprocess.PIPE, encoding="utf8", errors="replace")
            wait_for(lambda: pc.pending, process)
            initial = pc.control.status()["epoch"]
            pc.approve()
            wait_for(lambda: pc.ack_epoch > initial, process)
            pc.begin("phone")
            assert pc.control.claim() is None
            out, _ = process.communicate(timeout=70)
            assert "INSTRUMENTATION_CODE: -1" in out, out
            final = pc.control.status()
            assert final["owner"] == "pc" and final["epoch"] >= initial + 3
            with closing(sqlite3.connect(data / "mutsumi.db")) as db:
                assert db.execute("SELECT count(*) FROM messages WHERE content='合成验收：握手时排队'").fetchone()[0] == 1
            print(json.dumps({"device": serial, "owner": final["owner"], "epoch": final["epoch"],
                              "imported_once": True, "transport": "pinned HTTPS over USB"}, ensure_ascii=False))
        finally:
            if process and process.poll() is None:
                process.kill()
                process.communicate()
            subprocess.run([*prefix, "reverse", "--remove", port], check=False)
            pc.close()


if __name__ == "__main__":
    verify(Path(sys.argv[1]), sys.argv[2], Path(sys.argv[3]))
