"""Continue V5 installation with persistent progress and switch only after a local audio check."""
import json
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

from voice_download import curl, download

PROJECT = Path(__file__).resolve().parents[1]
ROOT = (PROJECT / "data")
SERVICE = ROOT / "GPT-SoVITS-v5"
PYTHON = SERVICE / "runtime/Scripts/python.exe"
STATUS = SERVICE / "deployment-status.json"


def status(stage, **extra):
    STATUS.write_text(json.dumps(dict(stage=stage,at=datetime.now().isoformat(),**extra),
                                 ensure_ascii=False,indent=2),encoding="utf-8")
    print(stage,flush=True)


def run(*args, cwd=SERVICE):
    subprocess.run(list(map(str,args)),cwd=cwd,check=True)


def dependencies():
    for package in ("torch-2.7.1", "torchaudio-2.7.1"):
        filename = package+"+cu128-cp312-cp312-win_amd64.whl"
        download("https://download.pytorch.org/whl/cu128/"+filename.replace("+","%2B"),SERVICE/filename)
    status("installing_cuda_runtime")
    run(PYTHON,"-m","pip","install",*[str(p) for p in SERVICE.glob("*2.7.1+cu128*.whl")],
        "--index-url","https://pypi.org/simple","--timeout","30","--retries","2")
    status("installing_voice_dependencies")
    run(PYTHON,"-m","pip","install","-r","requirements-v5-no-flash.txt","--timeout","30","--retries","2")
    run(PYTHON,"-m","pip","check")


def models():
    run(sys.executable,PROJECT/"scripts/prepare_sovits_v5.py",cwd=PROJECT)


def verify_and_switch():
    status("verifying_voice")
    sys.path.insert(0,str(PROJECT))
    from app.bootstrap import load_runtime_settings
    from app.config_store import ConfigStore
    from app.memory.db import Database
    from app.tts import TTSService
    from app.tts_audio import quality_error, read_wav
    settings = load_runtime_settings()
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    env["NLTK_DATA"] = str(SERVICE/"runtime/nltk_data")
    env["MPLCONFIGDIR"] = str(SERVICE/"cache/matplotlib")
    env["PATH"] = str(SERVICE)+os.pathsep+env["PATH"]
    log = (SERVICE/"verification.log").open("ab")
    process = subprocess.Popen([str(PYTHON),"api_v2.py","-a","127.0.0.1","-p","9881",
                                "-c","GPT_SoVITS/configs/mutsumi_v5.yaml"],
                               cwd=SERVICE,env=env,stdout=log,stderr=subprocess.STDOUT,
                               creationflags=subprocess.CREATE_NO_WINDOW)
    try:
        # Check an actual response and retain startup errors in verification.log.
        for _ in range(120):
            if process.poll() is not None:
                raise RuntimeError("V5 exited during startup; see verification.log")
            probe = subprocess.run(["curl.exe","-s","--max-time","2","http://127.0.0.1:9881/docs"],
                                   capture_output=True)
            if probe.returncode==0 and b"swagger" in probe.stdout.lower():
                break
            time.sleep(2)
        else:
            raise TimeoutError("V5 model startup timed out")
        request = SERVICE/"verification-request.json"
        text = "嗯。知道了。"
        new_references = ROOT/"voice_materials_v5/references"
        ref_settings = settings.model_copy()
        if (new_references/"voice_profile.json").exists():
            ref_settings.tts_ref_dir = str(new_references)
        service = TTSService(None,ref_settings)
        reference = service.ref_audio("calm")
        if reference is None:
            raise RuntimeError("No reference audio available")
        request.write_text(json.dumps(dict(text=text,text_lang="zh",prompt_lang=service.ref_prompt_language(reference),
                           ref_audio_path=str(reference),
                           prompt_text=service.ref_prompt_text(reference),media_type="wav",streaming_mode=False,
                           seed=42,sample_steps=4),ensure_ascii=False),encoding="utf-8")
        sample = SERVICE/"mutsumi-v5-check.wav"
        curl("-H","Content-Type: application/json","--data-binary","@"+str(request),
             "-o",sample,"http://127.0.0.1:9881/tts")
        issue = quality_error(read_wav(sample.read_bytes()),text)
        if issue:
            raise RuntimeError(issue)
    finally:
        process.terminate()
        try:
            process.wait(timeout=20)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
        log.close()
    db = Database(Path(settings.data_dir)/"mutsumi.db")
    keys = ("tts_python","tts_workdir","tts_server_config","tts_port","tts_api_url",
            "tts_autostart","tts_on_demand","tts_ref_dir")
    old = {k:getattr(settings,k) for k in keys}
    with db.write():
        if not db.get_meta("tts_before_v5"):
            db.set_meta("tts_before_v5",json.dumps(old,ensure_ascii=False))
        ConfigStore(db).save(dict(tts_python=str(PYTHON),tts_workdir=str(SERVICE),
                                 tts_server_config="GPT_SoVITS/configs/mutsumi_v5.yaml",
                                 tts_port=9881,tts_api_url="http://127.0.0.1:9881",
                                 tts_autostart=False,tts_on_demand=True,
                                 tts_ref_dir=ref_settings.tts_ref_dir))
    db.close()
    status("installed",sample=str(sample),restart_required=True)


if __name__=="__main__":
    try:
        if "--after-current" in sys.argv:
            while True:
                current = json.loads(STATUS.read_text(encoding="utf-8"))
                if current["stage"]=="installed":
                    break
                if current["stage"]=="failed":
                    raise RuntimeError("Original deployment failed: "+current.get("error",""))
                time.sleep(15)
        else:
            status("downloading_models_and_runtime")
            with ThreadPoolExecutor(max_workers=2) as pool:
                jobs=[pool.submit(dependencies),pool.submit(models)]
                for job in jobs:
                    job.result()
        verify_and_switch()
    except Exception as error:
        status("failed",error=str(error))
        raise
