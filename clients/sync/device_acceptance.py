"""Show a one-time QR for a real handset and test handoff on an isolated private replica."""
import json
import shutil
import sqlite3
import sys
import time
import tkinter as tk
from contextlib import closing
from pathlib import Path
from tkinter import ttk

import qrcode
from PIL import ImageTk

from clients.sync.link import Link
from clients.sync.replica import PORTABLE_DIRS, PORTABLE_FILES, clone_db


def main():
    source, root, output = map(Path,sys.argv[1:4])
    data=root/"data"
    address=sys.argv[4] if len(sys.argv)>4 else "127.0.0.1"
    resuming=(root/"coordinator"/"control.db").is_file()
    if not resuming:
        data.mkdir(parents=True,exist_ok=False)
        clone_db(source/"mutsumi.db",data/"mutsumi.db")
        for name in PORTABLE_FILES:
            if (source/name).is_file():
                shutil.copy2(source/name,data/name)
        for folder in PORTABLE_DIRS:
            if (source/folder).exists():
                shutil.copytree(source/folder,data/folder)
    # The coordinator needs no model credentials for this test.
    with closing(sqlite3.connect(data/"mutsumi.db")) as db:
        db.execute("PRAGMA secure_delete=ON")
        db.execute("DELETE FROM settings")
        db.commit()
        db.execute("VACUUM")
        expected={table:db.execute("SELECT count(*) FROM "+table).fetchone()[0] for table in ("episodes","messages","evidence")}
    directory=root/"coordinator"
    port=19482
    link=Link(directory,data,address,port)
    if resuming:
        link.revoke()
    win=tk.Tk()
    win.title("Android · 独立副本配对验收")
    win.attributes("-topmost",True)
    desc=ttk.Label(win,text="在手机上打开若叶睦伴侣 → 连接 → 扫描电脑二维码",padding=10)
    desc.pack()
    image=ttk.Label(win)
    image.pack()
    started=time.monotonic()
    renewed=0
    phase="pair"
    results=[]
    def record(status):
        output.write_text(json.dumps({"stage":status,"verified":results,"expected_rows":expected,"device_read_rows":link.last_counts},ensure_ascii=False,indent=2),encoding="utf8")
    def tick():
        nonlocal phase,renewed,link
        elapsed=time.monotonic()-started
        if phase=="pair":
            if link.pending:
                desc.configure(text="已接到手机配对请求，正在校验独立副本")
                link.approve()
                phase="download"
                record(phase)
            elif not renewed or elapsed-renewed>140:
                uri=link.invite(address)
                # Kept in the private test folder for the manual-link fallback on the same handset.
                (root/"invitation").write_text(uri,encoding="ascii")
                bmp=ImageTk.PhotoImage(qrcode.make(uri).convert("RGB").resize((450,450),0))
                image.configure(image=bmp)
                image.image=bmp
                renewed=elapsed
                record("waiting for scan")
        else:
            status=link.control.status()
            if status["phase"]=="ready" and status["epoch"] and link.last_counts==expected:
                if phase=="download":
                    results.append("Android opened the verified SQLite snapshot")
                    link.begin("phone")
                    phase="handoff"
                    desc.configure(text="手机已核对记忆条数，正在进行正常交接")
                elif phase=="handoff" and status["owner"]=="phone":
                    results.append("phone accepted control after complete copy")
                    link.close()
                    link=Link(directory,data,address,port)
                    phase="return"
                elif phase=="return" and status["owner"]=="pc":
                    results.append("restarted PC received control from Android")
                    record("passed")
                    win.after(500,win.destroy)
                    return
                record(phase)
        win.after(500,tick)
    win.after(20,tick)
    try:
        win.mainloop()
    finally:
        link.close()

if __name__=="__main__":
    main()
