import base64
import hashlib
import json
import sqlite3
from contextlib import closing
from io import BytesIO
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from PIL import Image
from test_p2_continuity import runtime_for, text

from scripts import cloud_recovery as recovery
from scripts import local_edge_worker as worker
from scripts.cloud_continuity import CloudOutbox
from scripts.cloud_gateway import create_gateway_app


def database(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE messages(id INTEGER)")
        db.execute("INSERT INTO messages VALUES(1)")


def mirror(tmp_path):
    src = tmp_path / "latest-mirror"
    database(src/"mutsumi.db")
    database(src/recovery.CONTROL)
    (src/"media").mkdir()
    (src/"media"/"original").write_bytes(b"original")
    recovery.inspect(src,seal=True)
    return src


def test_migrate_and_reject_tampering(tmp_path):
    src = mirror(tmp_path)
    assert recovery.drill(src)["main"] == {"messages":1}
    target = tmp_path/"destination"
    assert recovery.restore(src,target)["sealed"]
    with pytest.raises(ValueError):
        recovery.restore(src,target)
    (src/"media"/"original").write_bytes(b"tampered")
    with pytest.raises(ValueError):
        recovery.restore(src,tmp_path/"other")
    assert not (tmp_path/"other").exists()
    assert (target/"media"/"original").read_bytes()==b"original"


def test_failed_rename_recovers_previous(tmp_path, monkeypatch):
    from pathlib import Path
    src = mirror(tmp_path)
    backup = tmp_path/"test.db"
    database(backup)
    def mocked(client, stage, **kw):
        database(stage/recovery.CONTROL)
        return {"total":1}
    monkeypatch.setattr(worker,"sync_cloud_mirror",mocked)
    rename = Path.rename
    def fail_once(path,target):
        if path.name=="generation":
            raise OSError("locked")
        return rename(path,target)
    monkeypatch.setattr(Path,"rename",fail_once)
    with pytest.raises(OSError):
        worker._mirror_latest_backup(None,backup)
    assert recovery.inspect(src)[1]["files"]==3
    src.rename(tmp_path/".mirror-previous")
    worker._recover_generation(tmp_path)
    assert recovery.inspect(src)[1]["files"]==3


async def test_gateway_spools_all_kinds_and_resumes(tmp_path):
    online=False
    received=[]
    sent={}
    prefix=bytearray()
    dropped=False
    def cloud(request):
        nonlocal dropped
        if not online:
            raise httpx.ConnectError("offline")
        route=request.url.path.split("/api/clients/")[1]
        if route=="status":
            return httpx.Response(200,json=dict(mode="cloud_brain",app=True,running=True,owner="pc",phase="ready"))
        if route=="pictures":
            data=base64.b64decode(json.loads(request.content)["data"])
            return httpx.Response(200,json={"picture":hashlib.sha256(data).hexdigest()})
        if route=="media-input":
            return httpx.Response(200,json={"accepted":False,"offset":len(prefix),"prefix":hashlib.sha256(prefix).hexdigest()})
        if route.endswith("/chunk"):
            assert int(request.url.params["offset"])==len(prefix)
            prefix.extend(request.content)
            if not dropped:
                dropped=True
                raise httpx.ReadTimeout("lost acknowledgement")
            return httpx.Response(200,json={"offset":len(prefix)})
        if route.endswith("/finish"):
            received.append("media")
            return httpx.Response(200,json={"accepted":True,"digest":hashlib.sha256(prefix).hexdigest()})
        item=json.loads(request.content)
        assert item["id"] not in sent
        sent[item["id"]]=item
        received.append(route)
        return httpx.Response(200,json={"ok":True})
    rt=runtime_for(tmp_path,cloud)
    client=TestClient(create_gateway_app(rt), client=("127.0.0.1",4321),base_url="http://127.0.0.1")
    def post(path,data):
        result=client.post("/api/clients/"+path,json=data)
        assert result.status_code==200,result.text
        return result.json()
    def photo(color):
        f=BytesIO()
        Image.new("RGB",(24,24),color).save(f,"PNG")
        return post("pictures",{"data":base64.b64encode(f.getvalue()).decode()})["picture"]
    first=dict(text("together"),picture=photo("red"),original=photo("blue"))
    assert post("input",first)["queuedLocal"]
    doc={"id":str(uuid4()),"scene":"remote","name":"note.txt","data":"YWJj","at":1780000000}
    assert post("documents",doc)["queuedLocal"]
    raw=b"0"*(2*1024**2)+b"tail"
    info={"id":str(uuid4()),"scene":"together","name":"clip.mp4","at":1780000000,"size":len(raw)}
    path="media-input/"+info["id"]
    session=post("media-input",info)
    for offset in range(0,len(raw),session["chunk"]):
        block=raw[offset:offset+session["chunk"]]
        ack=client.post("/api/clients/"+path+"/chunk?offset="+str(offset)+"&digest="+hashlib.sha256(block).hexdigest(),
                        content=block,headers={"Content-Type":"application/octet-stream"})
        assert ack.json()["offset"]==offset+len(block)
    assert post(path+"/finish",{})["queuedLocal"]
    assert post("input",text())["pending"]==4
    rt.outbox=CloudOutbox(tmp_path,"fake","test")
    assert rt.outbox.status()["attachments"]==3
    online=True
    with pytest.raises(httpx.ReadTimeout):
        await rt.outbox.flush(rt)
    assert rt.outbox.status()["pending"]==2
    await rt.outbox.flush(rt)
    assert received==["input","documents","media","input"]
    assert sent[first["id"]]==first and sent[doc["id"]]==doc and prefix==raw
    assert post(path+"/finish",{})["accepted"]
    with closing(rt.outbox._db()) as db:
        assert db.execute("SELECT count(*) FROM parts").fetchone()[0]==0
    await rt.http.aclose()


async def test_offline_privacy_and_withdraw(tmp_path):
    rt=runtime_for(tmp_path,lambda r:httpx.Response(503))
    client=TestClient(create_gateway_app(rt),client=("127.0.0.1",4321),base_url="http://127.0.0.1")
    first=text()
    await rt.outbox.submit(rt,first)
    url="/api/desktop/continuity/"+first["id"]+"/withdraw"
    assert client.post(url,headers={"Origin":"https://other.invalid"}).status_code==403
    assert client.post(url,json={}).json()["pending"]==0
    assert client.post(url,json={}).status_code==409
    await rt.http.aclose()
