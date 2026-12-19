import os
import subprocess
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

root=Path(__file__).resolve().parents[2]
work=root/"var/companion-build"
release=work/"release"
runtime=release/"MutsumiCompanion"
with ZipFile(work/"companion.zip","w",ZIP_DEFLATED,compresslevel=5) as out:
    for file in sorted(runtime.rglob("*")):
        if file.is_file():
            out.write(file,file.relative_to(runtime))
csc=Path(os.environ["WINDIR"])/"Microsoft.NET/Framework64/v4.0.30319/csc.exe"
subprocess.run([str(csc),"/nologo","/target:winexe","/utf8output","/reference:System.IO.Compression.dll",
                "/reference:System.IO.Compression.FileSystem.dll","/reference:System.Windows.Forms.dll","/reference:Microsoft.CSharp.dll",
                "/resource:"+str(work/"companion.zip")+",companion.zip","/out:"+str(release/"Mutsumi-Windows-Setup-preview.exe"),
                str(root/"clients/windows/Installer.cs")],check=True)
