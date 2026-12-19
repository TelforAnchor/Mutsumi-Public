"""隔离桌宠采样：不访问聊天服务，也不使用主人的配置/位置。"""
import argparse
import contextlib
import ctypes
import json
import os
import queue
import subprocess
import threading
import time
from pathlib import Path
from tempfile import TemporaryDirectory

from app.desktop.catalog import DEFAULTS, PROJECT_ROOT, catalog, save


def bench(seconds, game, smoke):

    with TemporaryDirectory(prefix="mutsumi-render-", dir=PROJECT_ROOT/"var") as temp:
        root = Path(temp)
        save(root, {**DEFAULTS, "scale": 1.65, "fps": 60, "model": "adv_live2d_mutsumi_007_casual_spring_01"})
        out = queue.Queue()
        with (root/"log").open("wb") as log:
            p = subprocess.Popen([str(PROJECT_ROOT/".venv-desktop/Scripts/python.exe"), "-m", "app.desktop.window",
                                  "--data-dir", temp], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log,
                                 encoding="utf-8", errors="replace", env={**os.environ,"PYTHONIOENCODING":"utf8"})
            def read():
                for line in p.stdout:
                    with contextlib.suppress(ValueError):
                        out.put(json.loads(line))
            thread = threading.Thread(target=read, daemon=True)
            thread.start()
            def send(**args):
                p.stdin.write(json.dumps(args)+"\n")
                p.stdin.flush()
            def status(match=lambda v: v.get("ready") and v.get("shapeBounds")):
                deadline=time.monotonic()+40
                while time.monotonic()<deadline and p.poll() is None:
                    try:
                        e=out.get(timeout=1)
                    except queue.Empty:
                        continue
                    if e.get("event")=="error":
                        raise RuntimeError(e)
                    if e.get("event")!="status":
                        continue
                    vals=e.get("values",{})
                    if match(vals):
                        return vals
                raise RuntimeError("renderer failed to present: "+(root/"log").read_text(errors="replace")[-500:])
            def cpu():
                ticks=[ctypes.c_ulonglong() for _ in range(4)]
                if not ctypes.windll.kernel32.GetProcessTimes(handle,*(ctypes.byref(t) for t in ticks)):
                    raise ctypes.WinError()
                return (ticks[2].value+ticks[3].value)/1e7
            try:
                start_status=status()
                pid=int((root/"desktop_pet.lock").read_bytes().splitlines()[0])
                kernel=ctypes.windll.kernel32
                kernel.OpenProcess.restype=ctypes.c_void_p
                handle=ctypes.c_void_p(kernel.OpenProcess(0x1000,False,pid))
                if not handle:
                    raise ctypes.WinError()
                if game:
                    send(action="budget",game=True)
                    start_status=status(lambda v:v.get("gameBudget") and v.get("targetFps")==45)
                t=time.perf_counter()
                before=cpu()
                time.sleep(seconds)
                utilization=100*(cpu()-before)/(time.perf_counter()-t)
                while not out.empty():
                    out.get_nowait()
                latest=status()
                assert latest["frames"] > start_status["frames"] and latest["visible"]
                print(json.dumps({"game":game,"cpu_one_core_pct":round(utilization,1), "startup":start_status,
                                  "latest":latest},ensure_ascii=True),flush=True)
                if smoke:
                    item=next(i for i in catalog() if i["id"]==start_status["model"])
                    motion=item["motions"][0]
                    send(action="motion",group=motion["group"],index=motion["index"])
                    status(lambda v:v.get("motionPhase")=="playing")
                    send(action="stop_motion")
                    send(action="expression",name=item["expressions"][0])
                    status(lambda v:v.get("expression")==item["expressions"][0])
                    send(action="hide")
                    h=status(lambda v:v.get("visible") is False and not v.get("frameTimerActive"))
                    h2=status(lambda v:v.get("visible") is False)
                    assert h["frames"]==h2["frames"]
                    send(action="show")
                    status(lambda v:v.get("visible") and v.get("frames",0)>h["frames"])
                    other=next(i for i in catalog() if i['id']!=item['id'])
                    send(action="configure",values={"model":other["id"]})
                    status(lambda v:v.get("model")==other["id"] and v.get("shapeBounds"))
                    print("motion, expression, hidden frame stop, resume, outfit: PASS",flush=True)
            finally:
                if p.poll() is None:
                    send(action="quit")
                    try:
                        p.wait(10)
                    except subprocess.TimeoutExpired:
                        p.terminate()
                        p.wait(5)
                if "handle" in locals():
                    kernel.CloseHandle(handle)
                p.stdin.close()
                thread.join(1)
                p.stdout.close()


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--seconds",type=int,default=8)
    parser.add_argument("--game",action="store_true")
    parser.add_argument("--smoke",action="store_true")
    a=parser.parse_args()
    bench(a.seconds,a.game,a.smoke)
