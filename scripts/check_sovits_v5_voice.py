"""Exercise the application TTS entry point and verify generated Chinese locally."""
import asyncio
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

import httpx

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(PROJECT))
from app.bootstrap import load_runtime_settings  # noqa: E402
from app.tts import TTSService  # noqa: E402
from app.tts_audio import read_wav  # noqa: E402

SAMPLES = [
    ("calm","嗯。知道了。"),
    ("calm","这里，很适合种蔬菜。"),
    ("happy","这次，没有失败。"),
    ("happy","生日快乐。这是给你的礼物。"),
    ("shy","想听我弹吉他吗？"),
    ("shy","你说的是昨天那一段吗？"),
    ("tired","有一点累。让我休息一会儿。"),
    ("worried","还需要更加努力地练习。"),
]


def compact(text):
    return re.sub(r"[^\u4e00-\u9fffa-z0-9]","",text.lower())


def edit_distance(a,b):
    row=list(range(len(b)+1))
    for i,left in enumerate(a,1):
        following=[i]
        for j,right in enumerate(b,1):
            following.append(min(row[j]+1,following[j-1]+1,row[j-1]+(left!=right)))
        row=following
    return row[-1]


def assess(rows):
    # ASR may choose traditional characters, which do not indicate a spoken mismatch.
    code = "import json,sys;from opencc import OpenCC;c=OpenCC('t2s');print(json.dumps([c.convert(t) for t in json.load(sys.stdin)],ensure_ascii=False))"
    normalized=subprocess.run(
        [str((PROJECT / "data")/"GPT-SoVITS-v5/runtime/Scripts/python.exe"),"-X","utf8","-c",code],
        input=json.dumps([r["recognized"] for r in rows],ensure_ascii=False),text=True,
        encoding="utf-8",capture_output=True,check=True)
    for row,text in zip(rows,json.loads(normalized.stdout), strict=False):
        row["recognized_simplified"]=text
        original=compact(row["text"])
        row["character_error_rate"]=edit_distance(original,compact(text))/max(1,len(original))
        row["passed"]=row["character_error_rate"]<=.35


async def main():
    settings=load_runtime_settings().model_copy()
    settings.tts_enabled=True
    settings.tts_on_demand=False
    settings.tts_api_url="http://127.0.0.1:9881"
    settings.tts_ref_dir=str((PROJECT / "data")/"voice_materials_v5/references")
    settings.tts_timeout_seconds=180
    settings.tts_top_p=1.0
    settings.tts_temperature=1.0
    settings.tts_speed=1.0
    service=TTSService(None,settings)
    async with httpx.AsyncClient(trust_env=False,timeout=2) as client:
        for _ in range(120):
            try:
                response=await client.get(settings.tts_api_url+"/docs")
                if response.status_code==200:
                    break
            except httpx.HTTPError:
                pass
            await asyncio.sleep(1)
        else:
            raise RuntimeError("V5 did not become ready")
    output=(PROJECT / "data")/"GPT-SoVITS-v5/voice-tests"
    output.mkdir(exist_ok=True)
    rows=[]
    for index,(emotion,text) in enumerate(SAMPLES,1):
        begin=time.monotonic()
        result=await service.synthesize(text,emotion=emotion)
        if not result.ok:
            raise RuntimeError(result.error)
        path=output/f"{index:02d}-{emotion}.wav"
        path.write_bytes(result.audio)
        audio=read_wav(result.audio)
        rows.append(dict(text=text,emotion=emotion,path=str(path),seconds=round(audio.count/audio.rate,3),
                         rate=audio.rate,synthesis_seconds=round(time.monotonic()-begin,3),
                         reference=str(service.ref_audio(emotion))))
        print("synthesized",index,emotion,flush=True)
    env=os.environ.copy()
    env["PYTHONIOENCODING"]="utf-8"
    asr=subprocess.Popen([settings.asr_python,str(PROJECT/"scripts/asr_worker.py"),"--serve"],
                         stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=(output/"asr.log").open("w"),
                         text=True,encoding="utf-8",env=env)
    try:
        for row in rows:
            asr.stdin.write(json.dumps(dict(model=str(settings.asr_model_dir),audio=row["path"],
                                           language="zh",device="cpu",compute_type="int8"))+"\n")
            asr.stdin.flush()
            response=json.loads(asr.stdout.readline())
            if response.get("error"):
                raise RuntimeError(response["error"])
            recognized=response["text"]
            original=compact(row["text"])
            row["recognized"]=recognized
            row["character_error_rate"]=edit_distance(original,compact(recognized))/max(1,len(original))
            row["passed"]=row["character_error_rate"]<=.35
            print(row["text"],"=>",recognized,row["passed"],flush=True)
    finally:
        asr.terminate()
        asr.wait(timeout=20)
    assess(rows)
    report=dict(at=datetime.now().isoformat(),samples=rows,passed=all(row["passed"] for row in rows))
    (output/"report.json").write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding="utf-8")
    if not report["passed"]:
        raise RuntimeError("Some speech did not match the requested text; see report.json")


if __name__=="__main__":
    if "--recheck" in sys.argv:
        path=(PROJECT / "data")/"GPT-SoVITS-v5/voice-tests/report.json"
        report=json.loads(path.read_text(encoding="utf-8"))
        assess(report["samples"])
        report["passed"]=all(r["passed"] for r in report["samples"])
        path.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding="utf-8")
        print(json.dumps(report,ensure_ascii=False,indent=2))
        if not report["passed"]:
            raise SystemExit(1)
    else:
        asyncio.run(main())
