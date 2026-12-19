"""Recognize single media shares and acquire only publicly playable provider media."""

from __future__ import annotations

import base64
import contextlib
import html
import json
import re
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import parse_qs, urljoin, urlsplit
from xml.etree import ElementTree

import httpx

from app.omni_media import MediaProcessError, probe, run

AUDIO = {".wav", ".mp3", ".flac", ".m4a", ".aac", ".ogg", ".opus", ".aiff", ".ape", ".wma", ".amr"}
VIDEO = {".mp4", ".m4v", ".webm", ".mov", ".mkv", ".avi", ".flv"}
PAGES = ("y.qq.com", "music.163.com", "163cn.tv", "b23.tv", "bilibili.com", "bili2233.cn")
CDNS = (
    "qq.com",
    "qq.com.cn",
    "gtimg.cn",
    "qqmusic.qq.com",
    "music.126.net",
    "music.163.com",
    "bilivideo.com",
    "bilivideo.cn",
    "biliapi.net",
    "qqmusic.com",
)
LINK = re.compile(r"https?://[^\s<>「」【】（）。，！？\x22']+", re.I)
LIMIT = 384 * 1024**2


def hosted(url, hosts):
    try:
        u = urlsplit(url)
        return (
            u.scheme in ("http", "https")
            and u.username is None
            and u.password is None
            and u.port in (None, 80, 443)
            and any(u.hostname == h or (u.hostname or "").endswith("." + h) for h in hosts)
        )
    except ValueError:
        return False


class MediaUnavailable(ValueError):
    """An acquisition failure safe to show without exposing source URLs or headers."""


def media_links(text):
    links = (value.rstrip(").,!?;]}") for value in LINK.findall(text))
    return list(dict.fromkeys(url for url in links if hosted(url, PAGES)))


def acquisition_error(exc):
    if isinstance(exc, httpx.HTTPStatusError):
        status = exc.response.status_code
    elif isinstance(exc, MediaProcessError):
        match = re.search(rb"HTTP (?:Error )?(403|404|410|412|429)\b", exc.stderr, re.I)
        status = int(match[1]) if match else 0
        if b"geo restrict" in exc.stderr.lower():
            return "平台提示此媒体在当前地区不可播放"
    elif isinstance(exc, TimeoutError | httpx.TimeoutException):
        return "等待平台提供媒体超时"
    elif isinstance(exc, httpx.RequestError):
        return "服务器暂时无法连接媒体平台"
    else:
        return ""
    return {
        403: "平台拒绝了媒体访问（HTTP 403）",
        404: "平台返回媒体不存在（HTTP 404）",
        410: "平台返回媒体已失效（HTTP 410）",
        412: "平台拒绝了服务器读取该链接（HTTP 412）",
        429: "平台限制了请求频率（HTTP 429）",
    }.get(status, "")


@dataclass
class Share:
    kind: str
    title: str = ""
    page: str = ""
    audio: str = ""
    preview: str = ""
    file: dict | None = None
    length: float = 0


def _card_fields(data):
    values = {}

    def visit(obj):
        if isinstance(obj, dict):
            for key, value in obj.items():
                if isinstance(value, str | int | float) and value:
                    values.setdefault(key.lower(), str(value))
                elif isinstance(value, dict | list):
                    visit(value)
        elif isinstance(obj, list):
            for child in obj:
                visit(child)

    visit(data)
    return values


def from_segment(seg):
    d = seg.data
    if seg.type in ("file", "video"):
        name = str(d.get("name") or d.get("file_name") or d.get("fileName") or d.get("file") or "")
        ext = Path(name).suffix.lower()
        if seg.type == "video" or ext in VIDEO:
            return [Share("video", Path(name).name, file=d)]
        if ext in AUDIO or str(d.get("mime", "")).startswith("audio/"):
            return [Share("audio", Path(name).name, file=d)]
        return []
    if seg.type == "text":
        text = str(d.get("text", ""))
        pages = media_links(text)
        for bid in re.findall(r"(?<![a-zA-Z0-9])(BV[a-zA-Z0-9]{10})(?![a-zA-Z0-9])", LINK.sub("", text)):
            pages.append("https://www.bilibili.com/video/" + bid)
        return [Share("page", page=url) for url in dict.fromkeys(pages)]
    if seg.type not in ("json", "xml", "music"):
        return []
    obj = d
    if seg.type in ("json", "xml"):
        raw = d.get("data", "")
        if isinstance(raw, str):
            if len(raw) > 160000:
                return []
            try:
                if seg.type == "json":
                    obj = json.loads(raw)
                else:
                    if "<!" in raw:
                        return []
                    obj = [{**el.attrib, el.tag: el.text or ""} for el in ElementTree.fromstring(raw).iter()]
            except (ValueError, ElementTree.ParseError):
                return []
        else:
            obj = raw
    fields = _card_fields(obj)
    urls = [
        html.unescape(fields[k])
        for k in ("jumpurl", "qqdocurl", "url", "contentjumpurl", "musicurl", "actiondata")
        if k in fields
    ]
    page = next((u for u in urls if hosted(u, PAGES)), "")
    sid = fields.get("id", "")
    if not page and seg.type == "music" and sid.isalnum():
        if fields.get("type") == "163":
            page = "https://music.163.com/song?id=" + sid
        elif fields.get("type") == "qq":
            page = "https://y.qq.com/n/ryqq/songDetail/" + sid
    direct = next(
        (
            fields[k]
            for k in ("musicdataurl", "audio", "audiourl", "musicurl", "playurl")
            if k in fields and hosted(fields[k], CDNS) and fields[k] != page
        ),
        "",
    )
    preview = next(
        (
            fields[k]
            for k in ("previewurl", "trialurl", "tryurl", "试听")
            if k in fields and hosted(fields[k], CDNS)
        ),
        "",
    )
    if fields.get("ispreview", "").lower() in ("true", "1") or fields.get("istrial", "").lower() in (
        "true",
        "1",
    ):
        preview, direct = direct or preview, ""
    identified = (
        page
        or direct
        or preview
        or seg.type == "music"
        or fields.get("apptype") == "music"
        or any(
            marker in fields.get(key, "")
            for key in ("app", "appname", "tag", "desc", "prompt")
            for marker in ("QQ音乐", "网易云音乐", "哔哩哔哩", "com.tencent.structmsg.music")
        )
    )
    if not identified:
        return []
    length = fields.get("duration", "")
    return [
        Share(
            "page",
            fields.get("title", "")[:180],
            page,
            direct,
            preview,
            length=float(length) if re.fullmatch(r"\d{1,5}(?:\.\d+)?", length) else 0,
        )
    ]


def canonical(url):
    u = urlsplit(url.replace("/#/", "/"))
    q = parse_qs(u.query)
    if hosted(url, ("music.163.com",)):
        sid = q.get("id", [""])[0]
        if "song" in u.path and sid.isdigit():
            return "https://music.163.com/song?id=" + sid
    if hosted(url, ("y.qq.com",)):
        mid = (q.get("songmid") or q.get("songid") or [""])[0]
        if not mid:
            m = re.search(r"/(?:songDetail|song)/(\w+)", u.path)
            mid = m[1] if m else ""
        if mid and mid.isalnum():
            return "https://y.qq.com/n/ryqq/songDetail/" + mid
    if hosted(url, ("bilibili.com",)):
        match = re.search(r"/(video/(?:BV[\w]+|av\d+)|audio/au\d+)", u.path, re.I)
        if match:
            part = q.get("p", [""])[0]
            return "https://www.bilibili.com/" + match[1] + ("?p=" + part if part.isdigit() else "")
    return ""


async def resolve_page(http, url):
    for _ in range(6):
        if not hosted(url, PAGES):
            break
        page = canonical(url)
        if page:
            if page.startswith("https://y.qq.com/") and page.rsplit("/", 1)[-1].isdigit():
                request = {
                    "detail": {
                        "module": "music.pf_song_detail_svr",
                        "method": "get_song_detail_yqq",
                        "param": {"song_id": int(page.rsplit("/", 1)[-1]), "song_type": 0},
                    }
                }
                result = await http.get(
                    "https://u.y.qq.com/cgi-bin/musicu.fcg", params={"data": json.dumps(request)}
                )
                result.raise_for_status()
                mid = result.json().get("detail", {}).get("data", {}).get("track_info", {}).get("mid", "")
                if re.fullmatch(r"[a-zA-Z0-9]+", mid):
                    return "https://y.qq.com/n/ryqq/songDetail/" + mid
            return page
        async with http.stream("GET", url) as r:
            if not r.is_redirect:
                r.raise_for_status()
                break
            url = urljoin(url, r.headers.get("location", ""))
    return ""


async def fetch(http, url, path):
    for _ in range(6):
        if not hosted(url, CDNS):
            break
        async with http.stream("GET", url) as r:
            if r.is_redirect:
                url = urljoin(url, r.headers.get("location", ""))
                continue
            r.raise_for_status()
            if (
                "text/" in r.headers.get("content-type", "")
                or int(r.headers.get("content-length") or 0) > LIMIT
            ):
                break
            with path.open("wb") as out:
                async for chunk in r.aiter_bytes():
                    if out.tell() + len(chunk) > LIMIT:
                        raise ValueError("文件过大")
                    out.write(chunk)
            if path.stat().st_size:
                return path
            break
    raise ValueError("没有可读取的公开媒体")


async def acquire(share, work, client, settings, *, audio_only=False):
    """Return path, medium, coverage evidence, catalogue duration and resolved title."""
    async with httpx.AsyncClient(timeout=30, trust_env=False, headers={"User-Agent": "Mozilla/5.0"}) as http:
        if share.file is not None:
            d = share.file
            roots = [
                settings.data_dir / "video",
                settings.data_dir / "media",
                Path.home() / "Documents/Tencent Files",
            ]
            if getattr(settings, "napcat_path", ""):
                roots.append(Path(settings.napcat_path))
            for key in ("path", "file", "url"):
                candidate = Path(str(d.get(key) or ""))
                if candidate.is_absolute() and candidate.suffix.lower() in AUDIO | VIDEO:
                    resolved = candidate.resolve()
                    if any(resolved.is_relative_to(root.resolve()) for root in roots) and resolved.is_file():
                        return resolved, share.kind, "附件", 0, share.title
            ident = d.get("file_id") or d.get("file")
            if ident and not re.search(r"[/\\:]", str(ident)):
                try:
                    info = await client.call(
                        "get_file", {"file_id": str(ident), "file": str(ident)}, timeout=60, retries=0
                    )
                    for key in ("file", "path", "file_path"):
                        if info.get(key):
                            path = Path(str(info[key]))
                            if path.is_absolute() and path.is_file():
                                return path, share.kind, "附件", 0, share.title
                    if info.get("base64"):
                        path = work / "attachment"
                        path.write_bytes(base64.b64decode(info["base64"], validate=True))
                        return path, share.kind, "附件", 0, share.title
                    if hosted(info.get("url", ""), CDNS):
                        return (
                            await fetch(http, info["url"], work / "file"),
                            share.kind,
                            "附件",
                            0,
                            share.title,
                        )
                except (OSError, ValueError, RuntimeError, TimeoutError, httpx.HTTPError):
                    pass
            return await fetch(http, d.get("url", ""), work / "file"), share.kind, "附件", 0, share.title
        page = ""
        failure = ""
        if share.page:
            try:
                page = await resolve_page(http, share.page)
            except (ValueError, httpx.HTTPError) as exc:
                failure = acquisition_error(exc)
        if page:
            kind = "video" if "/video/" in page else "audio"
            fmt = (
                "bestaudio/best"
                if kind == "audio" or audio_only
                else "bestvideo[height<=720]+bestaudio/best[height<=720]/best"
            )
            try:
                await run(
                    [
                        sys.executable,
                        "-m",
                        "yt_dlp",
                        "--ignore-config",
                        "--no-playlist",
                        "--playlist-items",
                        "1",
                        "--no-progress",
                        "--no-warnings",
                        "--no-cache-dir",
                        "--socket-timeout",
                        "12",
                        "--retries",
                        "1",
                        "--max-filesize",
                        "384M",
                        "--ffmpeg-location",
                        shutil.which(settings.ffmpeg_path) or settings.ffmpeg_path,
                        "--write-info-json",
                        "-f",
                        fmt,
                        "-o",
                        str(work / "item.%(ext)s"),
                        "--",
                        page,
                    ],
                    timeout=150,
                    capture_error=True,
                )
                info = json.loads((work / "item.info.json").read_text(encoding="utf-8"))
                path = next((p for p in work.glob("item.*") if p.suffix.lower() in AUDIO | VIDEO), None)
                if path:
                    length = float(info.get("duration") or share.length or 0)
                    if kind == "audio" and share.audio and length:
                        served, _ = await probe(settings, path)
                        if served < length - max(2, length * 0.015):
                            with contextlib.suppress(ValueError, OSError, httpx.HTTPError):
                                alternative = await fetch(http, share.audio, work / "card-audio")
                                other, _ = await probe(settings, alternative)
                                if other > served + 1:
                                    path = alternative
                    return (
                        path,
                        kind,
                        "平台媒体",
                        length,
                        str(info.get("title") or share.title),
                    )
            except (TimeoutError, ValueError, OSError) as exc:
                failure = acquisition_error(exc) or failure
        # A card may supply a short playable excerpt even when the catalogue URL is unavailable.
        options = [(share.audio, "卡片可播放部分")]
        if page.startswith("https://music.163.com/song?id="):
            options.insert(
                0,
                (
                    "https://music.163.com/song/media/outer/url?id=" + page.split("=")[1] + ".mp3",
                    "平台可播放部分",
                ),
            )
        options.append((share.preview, "试听"))
        for link, coverage in options:
            if link:
                try:
                    return (
                        await fetch(http, link, work / "playable"),
                        "audio",
                        coverage,
                        share.length,
                        share.title,
                    )
                except (ValueError, httpx.HTTPError) as exc:
                    failure = failure or acquisition_error(exc)
        raise MediaUnavailable(failure or "只取得分享信息，平台没有提供可播放的媒体")
