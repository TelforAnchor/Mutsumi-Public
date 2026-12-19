"""Build and verify an APK using explicit Android SDK, JDK and ZXing core paths."""
import argparse
import json
import os
import re
import secrets
import shutil
import subprocess as sp
import sys
import tempfile
from pathlib import Path
from zipfile import ZipFile

from PIL import Image


def prepare_art(root, assets, staging):
    art = root / "app/admin/companion_art"
    masks = assets / "masks"
    thumbs = assets / "thumbs"
    masks.mkdir()
    thumbs.mkdir()
    shutil.copytree(art / "icons", assets / "icons", ignore=shutil.ignore_patterns("*.ico", "app.png"))
    manifest = []
    for source in sorted((art / "masks").glob("[0-9][0-9]_*.png")):
        number = source.stem[:2]
        shutil.copyfile(source, masks / (number + ".png"))
        with Image.open(source) as thumbnail:
            thumbnail.thumbnail((152, 200), Image.Resampling.LANCZOS)
            thumbnail.save(thumbs / (number + ".png"), optimize=True)
        manifest.append({"id": number, "name": source.stem.replace("_", " · ")})
    (assets / "masks.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf8")
    resources = staging / "res/drawable-nodpi"
    resources.mkdir(parents=True)
    with Image.open(art / "icons/app.png") as icon:
        icon.thumbnail((192, 192), Image.Resampling.LANCZOS)
        icon.save(resources / "app_icon.png", optimize=True)


def main():
    p=argparse.ArgumentParser()
    p.add_argument("--device-test",action="store_true",help="Build an isolated instrumentation APK with synthetic records")
    p.add_argument("--version-code",type=int,default=0,help="Override android:versionCode")
    p.add_argument("--version-name",type=str,default="",help="Override android:versionName")
    p.add_argument("--output", type=Path, help="Write the signed APK to this path")
    for k in ("jdk","tools","platform","zxing"):
        p.add_argument("--"+k,type=Path,required=True)
    a=p.parse_args()
    root=Path(__file__).resolve().parents[2]
    src=root/"clients/android"
    work=root/"var/companion-build"
    out=work/"release"
    out.mkdir(exist_ok=True,parents=True)
    keys=work/"signing"
    keys.mkdir(exist_ok=True)
    pwd=keys/"password"
    ks=keys/"android.p12"
    if not pwd.exists():
        pwd.write_text(secrets.token_urlsafe(40),encoding="ascii")
    env={**os.environ,"COMPANION_SIGN_PASSWORD":pwd.read_text("ascii")}
    def run(*args):
        sp.run([str(i) for i in args],check=True,env=env)
    jdk=a.jdk/"bin"
    java=jdk/"java.exe"
    if not ks.exists():
        run(jdk/"keytool.exe","-genkeypair","-alias","companion","-keyalg","RSA","-keysize","3072","-validity","10000","-keystore",ks,"-storepass:env","COMPANION_SIGN_PASSWORD","-dname","CN=Mutsumi Companion")
    with tempfile.TemporaryDirectory(dir=work) as folder:
        d=Path(folder)
        classes=d/"classes"
        dex=d/"dex"
        assets=d/"assets"
        for dest in (classes,dex,assets):
            dest.mkdir()
        prepare_art(root, assets, d)
        xml_src = src / "res/xml"
        if xml_src.is_dir():
            shutil.copytree(xml_src, d / "res/xml", dirs_exist_ok=True)
        drawable_src = src / "res/drawable"
        if drawable_src.is_dir():
            shutil.copytree(drawable_src, d / "res/drawable", dirs_exist_ok=True)
        (assets/"core_compiled.md").write_bytes((root/"app/persona/core_compiled.md").read_bytes())
        shutil.copyfile(root/"app/admin/picture-editor.html",assets/"picture-editor.html")
        shutil.copyfile(a.platform,d/"android.jar")
        manifest=(src/"AndroidManifest.xml").read_text("utf8")
        if a.version_code > 0:
            manifest = re.sub(r'android:versionCode="\d+"', f'android:versionCode="{a.version_code}"', manifest, count=1)
        if a.version_name:
            manifest = re.sub(r'android:versionName="[^"]+"', f'android:versionName="{a.version_name}"', manifest, count=1)
        java_sources=list(src.glob("*.java"))
        if a.device_test:
            sys.path.insert(0,str(root))
            from app.companion.autonomy import ASSOCIATION_POLICY

            (assets/"association-policy.json").write_text(json.dumps(ASSOCIATION_POLICY),encoding="utf8")
            manifest=manifest.replace('android:label="若叶睦伴侣 · 公开版"','android:label="伴侣开发验收"')
            manifest=manifest.replace('package="app.mutsumi.community"','package="app.mutsumi.community.qa"').replace('android:name=".','android:name="app.mutsumi.community.').replace('app.mutsumi.community.camera','app.mutsumi.community.qa.camera').replace('app.mutsumi.community.update','app.mutsumi.community.qa.update')
            manifest=manifest.replace("</manifest>",'<instrumentation android:name="app.mutsumi.community.DeviceChecks" android:targetPackage="app.mutsumi.community.qa"/></manifest>')
            manifest=manifest.replace('name="app.mutsumi.community.PhotoActivity" android:exported="false"','name="app.mutsumi.community.PhotoActivity" android:exported="true"')
            java_sources.append(src/"qa/DeviceChecks.java")
        (d/"AndroidManifest.xml").write_text(manifest,encoding="utf8")
        aapt = str(a.tools / "aapt2.exe")
        sp.run([aapt,"compile","--dir","res","-o","resources.zip"],cwd=d,check=True,env=env)
        sp.run([aapt,"link","-o","raw.apk","-I","android.jar","--manifest","AndroidManifest.xml","-A","assets","resources.zip"],cwd=d,check=True,env=env)
        run(jdk/"javac.exe","-encoding","UTF-8","-source","8","-target","8","-cp",os.pathsep.join(map(str,[a.platform,a.zxing])),"-d",classes,*java_sources)
        run(jdk/"jar.exe","cf",d/"app.jar","-C",classes,".")
        run(java,"-cp",a.tools/"lib/d8.jar","com.android.tools.r8.D8","--release","--lib",a.platform,"--min-api","26","--output",dex,d/"app.jar",a.zxing)
        with ZipFile(d/"raw.apk","a") as apk:
            apk.write(dex/"classes.dex","classes.dex")
        sp.run([str(a.tools/"zipalign.exe"),"-f","4","raw.apk","aligned.apk"],cwd=d,check=True,env=env)
        apk = a.output or (work/"device-tests.apk" if a.device_test else out/"Mutsumi-Android-preview.apk")
        apk.parent.mkdir(parents=True, exist_ok=True)
        run(java,"-jar",a.tools/"lib/apksigner.jar","sign","--ks",ks,"--ks-pass","env:COMPANION_SIGN_PASSWORD","--out",apk,d/"aligned.apk")
        run(java,"-jar",a.tools/"lib/apksigner.jar","verify","--verbose",apk)

if __name__=="__main__":
    main()
