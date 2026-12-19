import base64
import hashlib
import http.client
import json
import ssl
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

from app.admin.api import get_context
from app.admin.clients_api import router
from app.config import Settings
from clients.sync import avatars
from clients.sync.avatars import AVATAR_ROLES, MAX_AVATAR_BYTES, avatar_path, avatar_versions, store_avatar
from clients.sync.host import HostedChannels
from clients.sync.link import Link
from clients.sync.verify import Client

EMPTY = dict.fromkeys(AVATAR_ROLES, "")
ADMIN = "/api/clients/avatars"
ANDROID = Path("clients/android")
ANDROID_NS = "{http://schemas.android.com/apk/res/android}"


def encode(image, fmt, **kwargs):
    with BytesIO() as buffer:
        image.save(buffer, fmt, **kwargs)
        return base64.b64encode(buffer.getvalue()).decode("ascii")


@pytest.mark.parametrize(("fmt", "mode", "data_url"), [
    ("PNG", "RGBA", False), ("JPEG", "RGB", False), ("PNG", "RGBA", True),
])
def test_avatar_normalizes_to_square_and_versions_stored_png(tmp_path, fmt, mode, data_url):
    assert avatar_versions(tmp_path) == EMPTY
    assert avatar_path(tmp_path, "user") is None
    image = Image.new(mode, (1000, 400), "red")
    image.paste((10, 150, 40, 120) if mode == "RGBA" else (10, 150, 40), (300, 0, 700, 400))
    encoded = encode(image, fmt)
    if data_url:
        encoded = f"data:image/{fmt.lower()};base64,{encoded}"
    versions = store_avatar(tmp_path, "user", encoded)
    path = avatar_path(tmp_path, "user")
    assert path == tmp_path / "avatars/user.png"
    assert versions == {"user": hashlib.sha256(path.read_bytes()).hexdigest()[:16], "assistant": ""}
    assert json.loads(path.with_name("meta.json").read_text(encoding="utf-8")) == versions
    with Image.open(path) as saved:
        assert (saved.format, saved.mode, saved.size) == ("PNG", mode, (320, 320))
        for pixel in (saved.getpixel((10, 10)), saved.getpixel((310, 310))):
            assert pixel[1] > 130 and pixel[0] < 30
            if mode == "RGBA":
                assert pixel[3] == 120
    path.unlink()
    assert avatar_versions(tmp_path) == EMPTY


def test_avatar_applies_exif_orientation_without_upscaling(tmp_path):
    image = Image.new("RGB", (60, 40), "red")
    image.paste((0, 0, 255), (30, 0, 60, 40))
    exif = image.getexif()
    exif[274] = 6
    store_avatar(tmp_path, "assistant", encode(image, "JPEG", exif=exif))
    with Image.open(avatar_path(tmp_path, "assistant")) as saved:
        assert saved.size == (40, 40)
        assert saved.getpixel((20, 5))[0] > 230
        assert saved.getpixel((20, 35))[2] > 230
        assert 274 not in saved.getexif()


def test_rejects_invalid_avatar_uploads_and_paths(tmp_path):
    valid = encode(Image.new("RGB", (10, 10)), "PNG")
    for encoded in ("not base64!", "Y29ycnVwdA==", "data:text/plain;base64," + valid,
                    base64.b64encode(b"x" * (MAX_AVATAR_BYTES + 1)).decode("ascii")):
        with pytest.raises(ValueError):
            store_avatar(tmp_path, "user", encoded)
    with pytest.raises(ValueError):
        store_avatar(tmp_path, "../user", valid)
    with pytest.raises(ValueError):
        avatar_path(tmp_path, "worker")
    assert avatar_versions(tmp_path) == EMPTY


def test_avatar_concurrent_writes_and_failed_metadata_update(tmp_path, monkeypatch):
    user, assistant, replacement = (encode(Image.new("RGB", (8, 8), color), "PNG")
                                    for color in ("red", "blue", "green"))
    with ThreadPoolExecutor(2) as pool:
        uploads = [pool.submit(store_avatar, tmp_path, role, data)
                   for role, data in zip(AVATAR_ROLES, (user, assistant), strict=True)]
        for upload in uploads:
            upload.result()
    versions = avatar_versions(tmp_path)
    assert all(versions.values())
    path = avatar_path(tmp_path, "user")
    previous = path.read_bytes()
    replace = avatars._replace

    def fail_meta(target, raw):
        if target.name == "meta.json":
            raise OSError("metadata unavailable")
        replace(target, raw)

    monkeypatch.setattr(avatars, "_replace", fail_meta)
    with pytest.raises(OSError, match="metadata unavailable"):
        store_avatar(tmp_path, "user", replacement)
    assert path.read_bytes() == previous
    assert avatar_versions(tmp_path) == versions
    assert not list(path.parent.glob("*.tmp"))


def pair(link, role):
    device = Client(link)
    invitation = parse_qs(urlsplit(link.invite("127.0.0.1", allow_additional=True, role=role)).query)["invite"][0]
    device.token = device.call("/pair", {"invite": invitation, "name": role})["token"]
    link.approve()
    return device


def tls_png(device, path):
    link = device.link
    context = ssl.create_default_context(cafile=str(link.directory / "local.crt"))
    context.check_hostname = False
    with closing(http.client.HTTPSConnection("127.0.0.1", link.port, context=context, timeout=10)) as conn:
        conn.connect()
        assert hashlib.sha256(conn.sock.getpeercert(binary_form=True)).hexdigest() == link.pin
        conn.request("GET", path, headers={"Authorization": "Bearer " + device.token})
        response = conn.getresponse()
        assert response.status == 200
        assert response.getheader("Content-Type") == "image/png"
        return response.read()


def test_admin_and_pinned_tls_share_avatar_updates(tmp_path, db):
    with closing(Link(tmp_path / "pair", tmp_path, "127.0.0.1", 0, cloud_brain_mode=True)) as link:
        phone, other_phone, worker = (pair(link, role) for role in ("client", "client", "worker"))
        unpaired = Client(link)
        settings = Settings(_env_file=None, data_dir=tmp_path, client_channel_enabled=True, admin_token="avatar-admin")
        context = SimpleNamespace(settings=settings, sender=SimpleNamespace(),
                                  memory=SimpleNamespace(db=db, world_id="default", scheduler=SimpleNamespace()))
        context.channels = HostedChannels(context, link)
        app = FastAPI()
        app.include_router(router)
        app.dependency_overrides[get_context] = lambda: context
        red = encode(Image.new("RGB", (64, 32), "red"), "JPEG")
        blue = encode(Image.new("RGBA", (32, 64), "blue"), "PNG")
        with TestClient(app, headers={"X-Admin-Token": "avatar-admin"}) as web:
            assert web.get(ADMIN, headers={"X-Admin-Token": ""}).status_code == 401
            assert web.get(ADMIN).json() == {"avatars": EMPTY, **{
                role: {"version": "", "url": ""} for role in AVATAR_ROLES
            }}
            assert web.get(f"{ADMIN}/user").status_code == 404
            assert web.post(f"{ADMIN}/worker", json={"data": red}).status_code in (404, 422)
            assert web.post(f"{ADMIN}/user", json={"data": "bad"}).status_code == 422
            assert web.post(f"{ADMIN}/user", json={"data": red}, headers={"Origin": "https://other.example"}).status_code == 403
            assert phone.call("/avatars") == {"avatars": EMPTY}
            phone.call("/avatars/user", status=404)

            response = web.post(f"{ADMIN}/user", json={"data": "data:image/jpeg;base64," + red})
            assert response.status_code == 200
            payload = response.json()
            version = payload["avatars"]["user"]
            assert payload["user"] == {"version": version, "url": f"{ADMIN}/user?v={version}"}
            assert other_phone.call("/status")["avatars"] == payload["avatars"]
            assert phone.call("/avatars") == {"avatars": payload["avatars"]}
            assert hashlib.sha256(tls_png(phone, "/avatars/user")).hexdigest()[:16] == version

            synced = phone.call("/avatars/assistant", {"data": blue})
            assert synced["ok"] is True
            assert synced["avatars"]["user"] == version
            assert other_phone.call("/status")["avatars"] == synced["avatars"]
            assert web.get("/api/clients/status").json()["avatars"] == synced["avatars"]
            payload = web.get(ADMIN).json()
            assert payload["avatars"] == synced["avatars"]
            response = web.get(payload["assistant"]["url"])
            assert response.status_code == 200
            assert response.headers["content-type"] == "image/png"
            assert response.headers["cache-control"] == "private, no-store"
            assert response.content == tls_png(phone, "/avatars/assistant")
            assert hashlib.sha256(response.content).hexdigest()[:16] == payload["assistant"]["version"]

            replacement = web.post(f"{ADMIN}/user", json={"data": blue}).json()
            assert replacement["user"]["version"] != version
            assert replacement["assistant"] == payload["assistant"]
            assert phone.call("/status")["avatars"] == other_phone.call("/avatars")["avatars"] == replacement["avatars"]

            for device in (worker, unpaired):
                device.call("/avatars", status=403)
                for role in AVATAR_ROLES:
                    device.call(f"/avatars/{role}", status=403)
                    device.call(f"/avatars/{role}", {"data": red}, status=403)
            phone.call("/avatars/worker", {"data": red}, status=404)
            phone.call("/avatars/user", {"data": "bad"}, status=409)
            assert web.get(ADMIN).json() == replacement


def test_web_avatar_picker_and_status_refresh_contract():
    html = Path("app/admin/companion.html").read_text(encoding="utf-8")
    for marker in ('id="avatarUserFile" accept="image/*"', 'id="avatarAssistantFile" accept="image/*"',
                   'chatAvatar(mine ? "user" : "assistant")', 'avatarFiles[role].click()',
                   'api(`avatars/${crop.role}`, "POST"', 'request(`avatars/${role}?v=${version}`',
                   'syncAvatarVersions(s.avatars)', 'syncAvatarVersions(result.avatars)',
                   '点击更换我的头像', '点击更换若叶睦头像', 'avatarCropDialog.showModal()'):
        assert marker in html


def test_android_m1_composer_avatar_and_notification_contracts():
    manifest = ET.parse(ANDROID / "AndroidManifest.xml").getroot()
    assert "android.permission.POST_NOTIFICATIONS" in {
        permission.attrib[ANDROID_NS + "name"] for permission in manifest.findall("uses-permission")
    }
    icon = ET.parse(ANDROID / "res/drawable/ic_stat_mutsumi.xml").getroot()
    assert icon.tag == "vector"
    assert icon.attrib[ANDROID_NS + "width"] == icon.attrib[ANDROID_NS + "height"] == "24dp"
    assert icon.findall("path")
    build = (ANDROID / "build.py").read_text(encoding="utf-8")
    assert 'shutil.copytree(drawable_src, d / "res/drawable"' in build
    assert '"-source","8","-target","8"' in build
    service = (ANDROID / "LinkSessionService.java").read_text(encoding="utf-8")
    for marker in ('"mutsumi-updates"', '"若叶睦消息与动态", NotificationManager.IMPORTANCE_LOW',
                   'ch.setSound(null, null)', 'ch.enableVibration(false)', 'ch.setShowBadge(true)',
                   '"ic_stat_mutsumi"', 'CompanionActivity.foregroundVisible', "WHERE role='assistant'",
                   '"lastNotifiedSeq"', 'status.optJSONObject("moments_notice")', '"lastNotifiedMomentSeq"',
                   'postUpdate(2, "若叶睦"', 'postUpdate(3,', '.setAutoCancel(true)'):
        assert marker in service
    activity = (ANDROID / "CompanionActivity.java").read_text(encoding="utf-8")
    peer = (ANDROID / "Peer.java").read_text(encoding="utf-8")
    editor = (ANDROID / "PhotoActivity.java").read_text(encoding="utf-8")
    for prefix in ("给你发张图", "给你看这张合照", "一起看看这张图", "前几天你看的", "刚看了你那篇"):
        assert all(prefix not in source for source in (activity, peer, editor))
    for marker in ('dp(34), dp(34)', 'Intent.ACTION_GET_CONTENT', 'peer.uploadAvatar(role, out.toByteArray())',
                   'peer.fetchAvatar(role, version)', 'notifications.cancel(2)', 'notifications.cancel(3)',
                   '"askedNotifyPerm"', 'picturePreview', '移除照片', '移除引用', '引用回复',
                   '"kind", "reading"', '"kind", "message"', 'b.optJSONObject("quote")',
                   'code==12)stagePhoto', 'text.isEmpty() && stagedPicture.isEmpty()',
                   'if (!displaySpeech.trim().isEmpty())', 'if (!imageOnly)'):
        assert marker in activity
    assert "setResult(RESULT_OK, attachment)" in editor
    assert "enqueueBody" not in editor
    for marker in ('"avatar_user_ver"', '"avatar_assistant_ver"', 'status.optJSONObject("avatars")',
                   'File avatarFile(String role)', 'File fetchAvatar(String role, String version)',
                   'void uploadAvatar(String role, byte[] pngOrJpeg)'):
        assert marker in peer
