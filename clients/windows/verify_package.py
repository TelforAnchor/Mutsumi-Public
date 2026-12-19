"""Run the shipped Windows installer and its bundled app against a new blank profile."""
import hashlib
import json
import os
import socket
import subprocess
import tempfile
from pathlib import Path
from zipfile import ZipFile


def main():
    project=Path(__file__).resolve().parents[2]
    work=project/"var/companion-build"
    release=work/"release"
    env={k:v for k,v in os.environ.items() if not k.startswith(("LLM_","ONEBOT_","MUTSUMI_","PYTHON"))}
    with tempfile.TemporaryDirectory(dir=work) as temp:
        root=Path(temp)
        setup=release/"Mutsumi-Windows-Setup-preview.exe"
        subprocess.run([str(setup),"--extract-to",str(root/"programs")],cwd=root,env=env,timeout=90,check=True)
        exe=next((root/"programs").glob("*/MutsumiCompanion.exe"))
        files=[p.relative_to(exe.parent).as_posix() for p in exe.parent.rglob("*") if p.is_file()]
        def forbidden(name):
            p=Path(name)
            return p.name in {".env","owner-binding.json","local.key","control.db"} or p.suffix.lower() in {".db",".sqlite",".p12",".pthmodel",".safetensors",".moc3",".ckpt",".wav",".ogg",".mp4"}
        assert not any(forbidden(name) for name in files)
        dest=root/"result.json"
        def free_port():
            with socket.socket() as sock:
                sock.bind(("127.0.0.1",0))
                return str(sock.getsockname()[1])
        result=subprocess.run([str(exe),"--profile",str(root/"new-user"),"--port",free_port(),"--admin-port",free_port(),"--smoke-result",str(dest)],env=env,cwd=root,timeout=75)
        facts=json.loads(dest.read_text("utf8")) if dest.is_file() else {"error":"no startup report","exit":result.returncode}
        assert result.returncode==0 and facts=={"bound":True,"owner":"pc","memory_rows":0,"api_configured":False,"snapshot":True},facts
        apk=release/"Mutsumi-Android-preview.apk"
        with ZipFile(apk) as z:
            assert not any(forbidden(f) for f in z.namelist())
        data={"clean_profile":facts,"installer_files_checked":len(files),"sha256":{f.name:hashlib.file_digest(f.open("rb"),"sha256").hexdigest() for f in (setup,apk)}}
        (work/"clean-package-check.json").write_text(json.dumps(data,indent=2),encoding="utf8")
        print(json.dumps(data))
if __name__=="__main__":
    main()
