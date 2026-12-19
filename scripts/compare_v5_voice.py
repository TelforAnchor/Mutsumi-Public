"""Local reference/segmentation comparison; never dispatches generated audio."""
import json
import sys
import time
from pathlib import Path

import httpx

PROJECT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(PROJECT))
from app.bootstrap import load_runtime_settings  # noqa: E402
from app.tts_audio import quality_error, read_wav  # noqa: E402

ROOT=(PROJECT / "data")
OUTPUT=ROOT/"GPT-SoVITS-v5/voice-comparison"
TEXT="你现在有空吗？有一段旋律，想弹给你听。"


def main():
    OUTPUT.mkdir(exist_ok=True)
    items=json.loads((ROOT/"voice_materials_v5/manifest.json").read_text(encoding="utf-8"))["items"]
    def find(prefix):
        return next(x for x in items if x["chinese_description"].startswith(prefix))
    cases=[
        ("safe-doubt",find("希望我弹"),"cut0"),
        ("safe-birthday",find("生日快乐"),"cut0"),
        ("safe-aroma",find("这是调香师"),"cut0"),
        ("safe-stage",find("刚才我在舞台"),"cut0"),
    ]
    url="http://127.0.0.1:9881"
    s=load_runtime_settings()
    headers={"X-Admin-Token":s.admin_token} if s.admin_token else {}
    with httpx.Client(trust_env=False,timeout=180) as client:
        client.post(f"http://127.0.0.1:{s.admin_port}/api/life/tts/start",headers=headers).raise_for_status()
        rows=[]
        for name,ref,cut in cases:
            start=time.monotonic()
            payload=dict(text=TEXT,text_lang="all_zh",ref_audio_path=ref["reference"],prompt_lang="ja",
                         prompt_text=ref["text"],text_split_method=cut,top_k=15,top_p=1.0,
                         temperature=1.0,speed_factor=1.0,seed=42,media_type="wav",
                         streaming_mode=False,parallel_infer=False,use_cuda_graph=False,
                         use_flash_attention=False,repetition_penalty=1.35)
            r=client.post(url+"/tts",json=payload)
            r.raise_for_status()
            path=OUTPUT/(name+".wav")
            path.write_bytes(r.content)
            w=read_wav(r.content)
            rows.append(dict(name=name,text=TEXT,path=str(path),reference=ref["reference"],
                             prompt=ref["text"],seconds=round(w.count/w.rate,3),
                             elapsed=round(time.monotonic()-start,3),quality_error=quality_error(w,TEXT)))
            print(rows[-1],flush=True)
        (OUTPUT/"candidates.json").write_text(json.dumps(rows,ensure_ascii=False,indent=2),encoding="utf-8")


if __name__=="__main__":
    main()
