"""End-to-end protocol acceptance using an online SQLite backup. The report contains counts only."""
import argparse
import http.client
import json
import shutil
import sqlite3
import ssl
import tempfile
import time
import uuid
from contextlib import closing
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from clients.sync.link import Link
from clients.sync.replica import (
    PORTABLE_DIRS,
    PORTABLE_FILES,
    clone_db,
    digest,
    project_mobile_snapshot,
    stable,
)


def compare(original, received):
    # Compare against a private v22 projection, including sqlite_sequence.
    with tempfile.TemporaryDirectory() as scratch:
        baseline = Path(scratch) / "expected.db"
        clone_db(original, baseline)
        with closing(sqlite3.connect(baseline)) as expected:
            project_mobile_snapshot(expected)
            expected.commit()
        return _compare_projected(baseline, received)


def _compare_projected(original, received):
    counts = {}
    with closing(sqlite3.connect(received)) as db:
        assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        for table in ("working_memory_cards", "latent_concerns", "persona_feedback"):
            assert not db.execute("SELECT 1 FROM sqlite_master WHERE name=?", (table,)).fetchone(), table
        for suffix in ("revisions", "batches", "sources", "entities", "edges"):
            assert not db.execute(
                "SELECT 1 FROM sqlite_master WHERE name=?", ("memory_" + suffix,)
            ).fetchone()
        db.execute("ATTACH DATABASE ? AS baseline", (str(original),))
        tables = [row[0] for row in db.execute("SELECT name FROM baseline.sqlite_master WHERE type='table' AND name!='settings'")]
        for table in tables:
            escaped = '"' + table.replace('"', '""') + '"'
            left = "SELECT * FROM baseline." + escaped
            right = "SELECT * FROM main." + escaped
            for a,b in ((left,right),(right,left)):
                assert db.execute(a + " EXCEPT " + b + " LIMIT 1").fetchone() is None, table
            counts[table] = db.execute("SELECT count(*) FROM main." + escaped).fetchone()[0]
            assert counts[table] == db.execute("SELECT count(*) FROM baseline." + escaped).fetchone()[0]
        from app.config import CONFIG_SECTIONS
        secret_keys = {"config."+field.key for section in CONFIG_SECTIONS for field in section.fields if field.secret}
        retained = {row[0] for row in db.execute("SELECT key FROM settings")}
        assert retained.isdisjoint(secret_keys)
    return counts


class Client:
    def __init__(self, link):
        self.link = link
        self.token = ""
        self.cache = {}
        self.downloads = 0
    def call(self,path,body=None,status=200):
        ctx=ssl.create_default_context(cafile=str(self.link.directory/"local.crt"))
        ctx.check_hostname=False
        with closing(http.client.HTTPSConnection("127.0.0.1",self.link.port,context=ctx,timeout=30)) as conn:
            conn.connect()
            assert digest(conn.sock.getpeercert(binary_form=True))==self.link.pin
            conn.request("POST" if body is not None else "GET",path,stable(body) if body is not None else None,
                         {"Authorization":"Bearer "+self.token})
            res=conn.getresponse()
            raw=res.read()
            assert res.status==status,(path,res.status,raw[:180] if res.status!=200 else "")
            return raw if path.startswith("/chunks/") else json.loads(raw)
    def receive(self,job,root):
        seen = set()
        for name,entry in job["snapshot"]["files"].items():
            dest=root/name
            assert dest.resolve().is_relative_to(root.resolve())
            dest.parent.mkdir(exist_ok=True,parents=True)
            with dest.open("wb") as fp:
                for chunk in entry["parts"]:
                    if chunk not in self.cache:
                        block=self.call("/chunks/"+chunk)
                        assert digest(block)==chunk
                        self.cache[chunk]=block
                        self.downloads+=1
                    fp.write(self.cache[chunk])
                    seen.add(chunk)
            assert dest.stat().st_size==entry["size"]
        assert digest(stable(job["snapshot"]["files"]))==job["snapshot"]["id"]
        return len(seen)
    def commit(self,job,**extra):
        return self.call("/commit",{"proof":job["proof"],"id":job["snapshot"]["id"],**extra})


def verify(source,work):
    with tempfile.TemporaryDirectory(dir=work) as tmp:
        root=Path(tmp)
        data=root/"private-copy"
        data.mkdir()
        clone_db(source/"mutsumi.db",data/"mutsumi.db")
        for name in PORTABLE_FILES:
            if (source/name).is_file():
                shutil.copy2(source/name,data/name)
        for name in PORTABLE_DIRS:
            if (source/name).is_dir():
                shutil.copytree(source/name,data/name)
        pc=Link(root/"coordinator",data,"127.0.0.1",0)
        try:
            phone=Client(pc)
            invite=parse_qs(urlsplit(pc.invite("127.0.0.1")).query)["invite"][0]
            body={"invite":invite,"name":"isolated-test"}
            phone.token=phone.call("/pair",body)["token"]
            phone.call("/status",status=403)
            pc.approve()
            phone.call("/pair",body,status=409)
            job=phone.call("/sync",{})
            key=str(uuid.uuid4())
            user={"role":"user","text":"内部同步验收","scene":"remote","at":int(time.time())}
            for _ in range(2):
                phone.call("/input",{"id":key,"body":user})
            assert pc.control.claim() is None
            sample=job["snapshot"]["files"]["mutsumi.db"]["parts"][0]
            phone.cache[sample]=phone.call("/chunks/"+sample)
            assert digest(phone.cache[sample])==sample
            assert phone.call("/sync",{})==job
            chunks=phone.receive(job,root/"phone")
            counts=compare(data/"mutsumi.db",root/"phone/mutsumi.db")
            for name in job["snapshot"]["files"]:
                if name!="mutsumi.db":
                    assert digest((data/name).read_bytes())==digest((root/"phone"/name).read_bytes())
            ack=phone.commit(job)
            assert ack==phone.commit(job) and ack["owner"]=="pc"
            assert pc.control.claim()==(key,user)
            response={**user,"text":"验收回执","role":"assistant"}
            pc.control.finish(key,response)
            assert pc.control.claim() is None
            first=pc.begin("phone")
            pc.close()
            pc=Link(root/"coordinator",data,"127.0.0.1",0)
            phone.link=pc
            assert phone.call("/sync",{})==first
            phone.call("/commit",{"proof":first["proof"],"id":"0"*64},status=409)
            downloads=phone.downloads
            phone.receive(first,root/"phone")
            assert phone.downloads==downloads
            grant=phone.commit(first)
            assert grant["owner"]=="phone"
            assert pc.control.claim() is None
            k=str(uuid.uuid4())
            returned=[{"id":k,"state":"done","body":user},{"id":"reply-"+k,"state":"done","body":response}]
            phone.call("/sync",{"events":returned,"epoch":grant["epoch"]-1},status=409)
            back=phone.call("/sync",{"events":returned,"epoch":grant["epoch"]})
            assert phone.call("/sync",{"events":returned,"epoch":grant["epoch"]})==back
            assert pc.control.claim() is None
            phone.receive(back,root/"phone")
            retained=compare(data/"mutsumi.db",root/"phone/mutsumi.db")
            assert retained["messages"]==counts["messages"]+2 and retained["companion_imports"]==2
            assert all(retained[t]==n for t,n in counts.items() if t not in ("messages","sqlite_sequence"))
            assert phone.commit(back)["owner"]=="pc"
            assert pc.control.claim() is None
            pc.revoke()
            phone.call("/status",status=403)
            return {"transport":"loopback HTTPS, simulated phone peer","compared_tables":len(counts),
                    "records":{k:counts[k] for k in ("messages","episodes","facts","claims","evidence","state","life_events")},
                    "files":len(job["snapshot"]["files"]),"unique_chunks":chunks,"unchanged_chunks_downloaded_on_reconnect":0,
                    "phone_messages_imported_once":2,"final_epoch":pc.control.status()["epoch"],
                    "checks":["pair approval and replay","queue during handshake","interrupted download resume","all portable DB rows both directions","attachment hashes","coordinator restart during handoff","invalid and duplicate acknowledgments","queued input deduplication","return replay","revoke"]}
        finally:
            pc.close()


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("source",type=Path)
    p.add_argument("work",type=Path)
    a=p.parse_args()
    result=verify(a.source,a.work)
    output=json.dumps(result,ensure_ascii=False,indent=2)
    print(output)
    (a.work/"replica-acceptance.json").write_text(output,encoding="utf8")
