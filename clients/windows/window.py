import os
import subprocess
import webbrowser
from pathlib import Path


def open_window(url):
    candidates=[Path(os.environ.get(name,"."))/"Microsoft/Edge/Application/msedge.exe" for name in ("ProgramFiles(x86)","PROGRAMFILES","LOCALAPPDATA")]
    for edge in candidates:
        if edge.is_file():
            subprocess.Popen([str(edge),"--app="+url],close_fds=True)
            return
    webbrowser.open(url)
