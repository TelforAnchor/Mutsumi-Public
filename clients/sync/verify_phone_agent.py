"""Exercise the Android agent with synthetic memories and the PC's configured providers.

Device instrumentation builds the payloads. The loopback USB relay supplies vendor
credentials only for the configured models. No production memory enters the fixture.
"""
import argparse
import hmac
import json
import secrets
import socketserver
import struct
import subprocess
import threading
from pathlib import Path

import httpx

from app.bootstrap import load_runtime_settings
from app.config import Settings


def verify(adb,serial,work):
    config=load_runtime_settings(Settings())
    slots={k:config.llm_slot(k) for k in ("chat","embedding","vision")}
    assert all(s.configured and s.base_url.startswith("https://") for s in slots.values())
    ticket=secrets.token_hex(24)
    results=[]
    class Handler(socketserver.StreamRequestHandler):
        def handle(self):
            self.request.settimeout(8)
            size=struct.unpack("!I",self.rfile.read(4))[0]
            if not 0<size<=65536:
                return
            m=json.loads(self.rfile.read(size))
            if not hmac.compare_digest(ticket,m.get("ticket","")) or len(results)>=10:
                return
            name=m["slot"]
            slot=slots[name]
            payload=m["payload"]
            route="/embeddings" if name=="embedding" else "/chat/completions"
            if route!=m["route"] or payload.get("model")!=slot.model:
                return
            url=slot.embeddings_url if name=="embedding" else slot.chat_completions_url
            record={"slot":name,"model":slot.model}
            results.append(record)
            try:
                response=httpx.post(url,headers={"Authorization":"Bearer "+slot.api_key},json=payload,timeout=90,follow_redirects=False)
                record["status"]=response.status_code
                response.raise_for_status()
                body=response.json()
                record.update(id=body.get("id"),usage=body.get("usage",{}))
            except (ValueError,httpx.HTTPError) as exc:
                body={"error":name+" "+str(record.get("status",type(exc).__name__))}
            content=json.dumps(body).encode()
            self.wfile.write(struct.pack("!I",len(content))+content)
    def device(*args,**kwargs):
        return subprocess.run([str(adb),"-s",serial,*args],check=True,**kwargs)
    with socketserver.TCPServer(("127.0.0.1",0),Handler) as server:
        port=str(server.server_address[1])
        thread=threading.Thread(target=server.serve_forever,daemon=True)
        thread.start()
        mapping="tcp:"+port
        try:
            device("reverse",mapping,mapping,stdout=subprocess.DEVNULL)
            flags=["-e","qa_port",port,"-e","ticket",ticket]
            for name,slot in slots.items():
                flags.extend(["-e",name+"_model",slot.model])
            out=device("shell","am","instrument","-w",*flags,"app.mutsumi.community.qa/app.mutsumi.community.DeviceChecks",
                       stdout=subprocess.PIPE,encoding="utf8",errors="replace",timeout=260).stdout
            passed="INSTRUMENTATION_CODE: -1" in out and "both identified" in out
            passed=passed and {r["slot"] for r in results if r.get("status")==200}==set(slots)
            record={"passed":passed,"transport":"Android request generation, USB test relay, configured HTTPS provider",
                    "provider_calls":results,"device_result":out.strip()}
            (work/"android-agent-provider.json").write_text(json.dumps(record,ensure_ascii=False,indent=2),"utf8")
            print(json.dumps(record,ensure_ascii=True))
            if not passed:
                raise SystemExit(1)
        finally:
            device("reverse","--remove",mapping,stdout=subprocess.DEVNULL)
            server.shutdown()

if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("adb",type=Path)
    parser.add_argument("serial")
    parser.add_argument("work",type=Path)
    a=parser.parse_args()
    verify(a.adb,a.serial,a.work)
