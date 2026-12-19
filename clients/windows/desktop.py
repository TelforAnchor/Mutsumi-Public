"""Independent desktop client. A separately installed profile never opens the running bot by accident."""
import argparse
import asyncio
import json
import msvcrt
import os
import secrets
import socket
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, simpledialog, ttk
from uuid import uuid4

import qrcode
from PIL import ImageTk

from app.companion.state import snapshot, update
from app.config import Settings
from app.qq.models import IncomingMessage, text_segment
from app.services import build
from clients.sync.link import Link


def settings_for(data):
    from app.private_owner import binding
    pin=binding(data)
    # A new app-only installation has its own stable local identity.
    return Settings(_env_file=None,data_dir=data,allowed_users=[pin["peer_id"] if pin else secrets.randbelow(2**30)+1],
                    asr_enabled=False,tts_enabled=False,napcat_autostart=False)

class Desktop:
    def __init__(self,root,home,port,host="0.0.0.0"):
        self.root=root
        self.home=home
        self.data=home/"data"
        self.data.mkdir(parents=True,exist_ok=True)
        self.profile_lock=(home/"instance.lock").open("a+b")
        self.profile_lock.seek(0)
        try:
            msvcrt.locking(self.profile_lock.fileno(),msvcrt.LK_NBLCK,1)
        except OSError as exc:
            raise ValueError("此档案的伴侣窗口已在运行") from exc
        self.ctx=build(settings_for(self.data))
        self.link=Link(home/"pair",self.data,host=host,port=port)
        self.link.view=self.life_view
        self.root.title("若叶睦 · 伴侣")
        self.root.geometry("760x640")
        self.scene=tk.StringVar(value="remote")
        self.notice=tk.StringVar()
        bar=ttk.Frame(root,padding=12)
        bar.pack(fill="x")
        for value,title in (("remote","聊天软件"),("together","主世界")):
            ttk.Radiobutton(bar,text=title,variable=self.scene,value=value,command=self.show_history).pack(side="left")
        for title,fn in (("连接手机",self.pair),("日程",self.schedule),("模型设置",self.configure),("退出并交接",self.handoff)):
            ttk.Button(bar,text=title,command=fn).pack(side="right",padx=3)
        self.history=tk.Text(root,wrap="word",font=("Microsoft YaHei UI",12),padx=18,pady=14,state="disabled")
        self.history.pack(fill="both",expand=True,padx=12)
        ttk.Label(root,textvariable=self.notice,padding=8).pack(anchor="w")
        bottom=ttk.Frame(root,padding=12)
        bottom.pack(fill="x")
        self.entry=ttk.Entry(bottom,font=("Microsoft YaHei UI",12))
        self.entry.pack(side="left",fill="x",expand=True)
        self.entry.bind("<Return>",lambda _:self.send())
        ttk.Button(bottom,text="动作",command=lambda:self.entry.insert(tk.INSERT,"（动作）")).pack(side="left")
        ttk.Button(bottom,text="发送",command=self.send).pack(side="left")
        self.link_status=""
        self.seen=None
        self.running=True
        self.exiting=False
        self.approval_seen=None
        self.error=""
        self.root.protocol("WM_DELETE_WINDOW",self.root.iconify)
        self.thread=threading.Thread(target=lambda:asyncio.run(self.process()),daemon=True)
        self.thread.start()
        self.tick()
    def configure(self):
        s=self.ctx.settings
        api=simpledialog.askstring("模型设置","兼容 OpenAI 的 API 地址",initialvalue=s.llm_chat_base_url)
        if not api:
            return
        model=simpledialog.askstring("模型设置","对话模型名称",initialvalue=s.llm_chat_model)
        if not model:
            return
        key=simpledialog.askstring("模型设置","API Key（留空沿用已保存的密钥）",show="*")
        if key is None:
            return
        values={"llm_chat_base_url":api.strip(),"llm_chat_model":model.strip()}
        if key:
            values["llm_chat_api_key"]=key.strip()
        applied,rejected=s.apply_config(values)
        self.ctx.config_store.save({k:getattr(s,k) for k in applied})
        if rejected:
            messagebox.showerror("配置",str(rejected))
    def life_view(self):
        view=self.ctx.memory.role_snapshot(self.ctx.clock.now())
        return {"current":view.public(),"phases":(view.plan or {}).get("phases",[])}
    def schedule(self):
        info=self.life_view()
        current=info["current"]
        lines=[current.get("location","")+" · "+current.get("activity",""),current.get("mood","")]
        for phase in info["phases"]:
            lines.append(f"{phase.get('start','')}–{phase.get('end','')}   {phase.get('event','')}")
        messagebox.showinfo("今日日程","\n".join(filter(None,lines)))
    def pair(self):
        try:
            addresses=socket.gethostbyname_ex(socket.gethostname())[2]
            host=simpledialog.askstring("连接手机","与手机相同网络的电脑 IP",initialvalue=next((x for x in addresses if not x.startswith("127.")),"127.0.0.1"))
            if not host:
                return
            code=self.link.invite(host.strip())
            panel=tk.Toplevel(self.root)
            panel.title("用手机伴侣扫码")
            image=ImageTk.PhotoImage(qrcode.make(code).convert("RGB").resize((320,320),0))
            label=ttk.Label(panel,image=image)
            label.image=image
            label.pack()
            ttk.Button(panel,text="复制配对链接",command=lambda:(panel.clipboard_clear(),panel.clipboard_append(code))).pack(pady=8)
        except Exception as exc:
            messagebox.showerror("连接手机",str(exc))
            if self.link.control.status()["owner"]=="pc" and messagebox.askyesno("换机","解除已配对的设备？"):
                self.link.revoke()
    def handoff(self):
        try:
            if self.link.control.status()["owner"]=="pc":
                with self.link.control.transaction() as db:
                    paired=db.execute("SELECT 1 FROM peers").fetchone()
                if paired:
                    self.link.begin("phone")
                    self.exiting=True
                    return
            self.shutdown()
        except ValueError as exc:
            messagebox.showinfo("交接",str(exc))
    def shutdown(self):
        self.running=False
        self.link.close()
        self.root.destroy()
    def send(self):
        text=self.entry.get().strip()
        if text:
            self.link.control.enqueue(str(uuid4()),{"role":"user","scene":self.scene.get(),"text":text,"at":int(time.time())})
            self.entry.delete(0,tk.END)
    def show_history(self):
        from app.companion.state import message_scene
        from app.llm.output import format_together_text

        with self.link.control.transaction() as db:
            rows=list(db.execute("SELECT body,state FROM events ORDER BY seq DESC LIMIT 500"))
        self.history.configure(state="normal")
        self.history.delete("1.0","end")
        for raw,state in reversed(rows):
            msg=json.loads(raw)
            recorded = message_scene(msg.get("scene"), msg.get("presence"))
            if recorded == self.scene.get():
                mine = msg["role"] == "user"
                text = msg["text"]
                if not mine and (recorded == "together" or not text.strip()):
                    text = format_together_text(text, (msg.get("cue") or {}).get("action", ""))
                self.history.insert("end", ("你" if mine else "睦") + "  " + text
                                    + ("  · 待处理" if state == "queued" else "") + "\n\n")
        self.history.configure(state="disabled")
        self.history.see("end")
        self.seen=rows
    def tick(self):
        pending=self.link.pending
        if pending and self.approval_seen!=pending["hash"]:
            self.approval_seen=pending["hash"]
            if messagebox.askyesno("连接手机","允许 "+pending["name"]+" 加入你的私人档案？"):
                try:
                    self.link.approve()
                except ValueError as exc:
                    messagebox.showerror("连接手机",str(exc))
        row=self.link.control.status()
        if self.exiting and row["owner"]=="phone" and row["phase"]=="ready" and row["epoch"]==self.link.ack_epoch:
            self.shutdown()
            return
        message="正在同步，输入已排队" if row["phase"]=="sync" else ("电脑总控" if row["owner"]=="pc" else "手机总控")
        if not self.ctx.models.is_available("chat"):
            message+=" · 请配置对话模型"
        self.notice.set(message+(" · "+self.error if self.error else ""))
        with self.link.control.transaction() as db:
            signature=tuple(db.execute("SELECT count(*),sum(state='done') FROM events").fetchone())
        if self.link_status!=signature:
            self.show_history()
            self.link_status=signature
        self.root.after(750,self.tick)
    async def process(self):
        while self.running:
            await asyncio.sleep(.25)
            if not self.ctx.models.is_available("chat"):
                continue
            event=self.link.control.claim()
            if not event:
                continue
            ident,b=event
            try:
                owner=self.ctx.access.owner()
                now=self.ctx.clock.now()
                state=snapshot(self.ctx.memory)
                if state["scene"]!=b["scene"]:
                    update(self.ctx.memory,{"scene":b["scene"],"scene_confirmed_at":now.isoformat()},source="client_scene",now=now)
                content=b["text"]
                mid=-int(ident.replace("-","")[:15],16)
                msg=IncomingMessage(mid,owner.peer_id,0,"private",content,[text_segment(content)],[],"",b["at"])
                self.ctx.sender.client=WindowDelivery(self.link.control,ident,b)
                await self.ctx.on_message(msg)
                # Commit this turn only when its memory-writing side effects have settled.
                while self.ctx.pipeline._after_tasks:
                    await asyncio.gather(*tuple(self.ctx.pipeline._after_tasks),return_exceptions=True)
                with self.link.control.transaction() as db:
                    db.execute("UPDATE events SET state='done' WHERE id=?",(ident,))
            except Exception as exc:
                self.error="消息需核对："+type(exc).__name__
                with self.link.control.transaction() as db:
                    db.execute("UPDATE events SET state='interrupted' WHERE id=?",(ident,))

class WindowDelivery:
    def __init__(self,control,ident,body):
        self.control,self.ident,self.body=control,ident,body
        self.index=0
    async def send_private_msg(self,user_id,segments):
        text="".join(s["data"]["text"] for s in segments if s["type"]=="text")
        if not text:
            raise ValueError("当前窗口不支持该附件")
        ident=f"reply-{self.ident}-{self.index}"
        self.index+=1
        with self.control.transaction() as db:
            self.control.append_in(db,ident,{"role":"assistant","scene":self.body["scene"],"text":text,"at":int(time.time())},"done")
            return db.execute("SELECT seq FROM events WHERE id=?",(ident,)).fetchone()[0]

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--profile",type=Path,default=Path(os.environ["LOCALAPPDATA"])/"MutsumiCompanionPublic")
    parser.add_argument("--port",type=int,default=19471)
    parser.add_argument("--smoke-result",type=Path)
    args=parser.parse_args()
    root=tk.Tk()
    try:
        if args.smoke_result:
            root.withdraw()
        window=Desktop(root,args.profile,args.port,"127.0.0.1" if args.smoke_result else "0.0.0.0")
        if args.smoke_result:
            def probe():
                owner=window.ctx.access.owner()
                facts={"bound":owner is not None,"owner":window.link.control.status()["owner"],
                       "memory_rows":window.ctx.memory.db.scalar("SELECT count(*) FROM messages"),
                       "api_configured":window.ctx.models.is_available("chat"),
                       "snapshot":bool(window.ctx.memory.role_snapshot(window.ctx.clock.now()).public())}
                args.smoke_result.write_text(json.dumps(facts),encoding="utf8")
                window.shutdown()
            root.after(350,probe)
        root.mainloop()
    except Exception as exc:
        if args.smoke_result:
            args.smoke_result.write_text(json.dumps({"error":repr(exc)}),encoding="utf8")
        else:
            messagebox.showerror("伴侣启动失败",str(exc))
        raise

if __name__=="__main__":
    main()
