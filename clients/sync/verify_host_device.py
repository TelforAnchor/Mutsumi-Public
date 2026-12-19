"""Exercise the production FastAPI lifespan twice against the already paired phone and a test copy."""
import json
import os
import shutil
import sqlite3
import sys
import time
from contextlib import closing
from pathlib import Path


def main():
    root=Path(sys.argv[1]).resolve()
    assert root.is_relative_to((Path.cwd()/"var/companion-build").resolve()) and root.name.startswith("test-android-")
    data=root/"data"
    if not (data/"client-pair").exists():
        shutil.copytree(root/"coordinator",data/"client-pair",ignore=shutil.ignore_patterns("chunks","manifest.json"))
    # Disable machine integrations in this copy. Keep the existing library, relationship and evidence.
    (data/"desktop_pet.json").write_text('{"enabled":false}',encoding="utf8")
    os.environ.update(MUTSUMI_DATA_DIR=str(data),MUTSUMI_CLIENT_LINK_ENABLED="true",MUTSUMI_CLIENT_LINK_PORT="19482",
                      MUTSUMI_WEATHER_ENABLED="false",MUTSUMI_NAPCAT_AUTOSTART="false",MUTSUMI_TTS_AUTOSTART="false",
                      MUTSUMI_ASR_PREWARM="false",MUTSUMI_RESOURCE_GAME_MODE="true",MUTSUMI_ADMIN_TOKEN="",
                      MUTSUMI_ONEBOT_MODE="reverse",MUTSUMI_ADMIN_PORT="19483")
    os.chdir(root)
    from fastapi.testclient import TestClient

    from app.main import app
    statefile=root/"../host-handset-check.json"
    def durable():
        with closing(sqlite3.connect((data/"client-pair/control.db").as_uri()+"?mode=ro",uri=True)) as db:
            return db.execute("select owner,epoch from control").fetchone()
    old=durable()[1]
    with TestClient(app) as http:
        deadline=time.monotonic()+130
        while time.monotonic()<deadline:
            s=http.get("/api/clients/status").json()
            if s.get("owner")=="pc" and s["epoch"]>old and s.get("online"):
                break
            time.sleep(.5)
        assert s.get("owner")=="pc" and s["epoch"]>old and s["online"],"手机未连接测试服务"
        assert http.get("/companion").is_success and http.get("/api/clients/life").is_success
        first=s["epoch"]
    handed=durable()
    assert handed[0]=="phone" and handed[1]>first,handed
    with TestClient(app) as http:
        status=http.get("/api/clients/status").json()
        assert status["owner"]=="pc" and status["epoch"]>handed[1]
        # Keep the acceptance profile in PC ownership after the final test exit.
        app.state.context.channels.link.last_contact=0
        app.state.context.channels.link.revoke()
    report={"pc_epoch":first,"phone_epoch":handed[1],"returned_pc_epoch":status["epoch"],"real_lifespan":True,"transport":"Wi-Fi"}
    statefile.write_text(json.dumps(report,indent=2),encoding="utf8")
    print(json.dumps(report))

if __name__=="__main__":
    main()
