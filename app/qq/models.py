"""内部消息模型。

外部世界（OneBot / 未来可能的别的协议）在这里被归一化，上层管线只认这些类型。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Literal

SegmentType = Literal["text", "image", "face", "at", "reply", "voice", "video", "file", "json", "xml", "music", "unknown"]

# OneBot 字符串格式里的 CQ 码： [CQ:type,key=value,...]
_CQ_RE = re.compile(r"\[CQ:([a-zA-Z_]+)((?:,[^\]]*)?)\]")
_CQ_KV_RE = re.compile(r",?([a-zA-Z_]+)=([^,\]]*)")


@dataclass(slots=True)
class Segment:
    type: str
    data: dict[str, Any] = field(default_factory=dict)
    source_message_id: int = 0

    def to_onebot(self) -> dict[str, Any]:
        return {"type": self.type, "data": self.data}


@dataclass(slots=True)
class ImageRef:
    """收到的图片。Phase 6 用它去下载并识别。"""

    file: str = ""
    url: str = ""
    summary: str = ""
    source_message_id: int = 0
    item: int = 0
    companion_picture: str = ""

    @property
    def retrievable(self) -> bool:
        return bool(self.file or self.url)


@dataclass(slots=True)
class IncomingMessage:
    """归一化后的入站消息。"""

    message_id: int
    user_id: int
    self_id: int
    message_type: Literal["private", "group"]
    text: str
    segments: list[Segment]
    images: list[ImageRef]
    sender_name: str
    timestamp: int
    raw: dict[str, Any] = field(default_factory=dict)
    receipt_ids: list[str] = field(default_factory=list)
    stored_user_id: int | None = None

    group_id: int | None = None
    sub_type: str = ""
    reply_to: int | None = None
    companion_meta: dict[str, Any] = field(default_factory=dict)

    @property
    def conversation_id(self) -> str:
        """会话标识。私聊按 QQ 号，群聊按群号。"""
        if self.message_type == "group" and self.group_id is not None:
            return f"group:{self.group_id}"
        return f"private:{self.user_id}"

    @property
    def is_private(self) -> bool:
        return self.message_type == "private"

    @property
    def has_image(self) -> bool:
        return bool(self.images)

    def display_text(self) -> str:
        """给日志看的短文本。"""
        text = self.text.strip() or ("[图片]" if self.has_image else "[非文本消息]")
        return text[:120]


# --------------------------------------------------------------------- builders


def text_segment(text: str) -> Segment:
    return Segment("text", {"text": text})


def image_segment(file: str) -> Segment:
    return Segment("image", {"file": file})


def face_segment(face_id: int | str) -> Segment:
    return Segment("face", {"id": str(face_id)})


def at_segment(user_id: int | str) -> Segment:
    return Segment("at", {"qq": str(user_id)})


def reply_segment(message_id: int | str) -> Segment:
    return Segment("reply", {"id": str(message_id)})


# ---------------------------------------------------------------------- parsing


def parse_segments(raw_message: Any) -> list[Segment]:
    """把 OneBot 的 message 字段（数组或 CQ 字符串）统一成 Segment 列表。"""
    if isinstance(raw_message, list):
        out: list[Segment] = []
        for item in raw_message:
            if not isinstance(item, dict):
                continue
            seg_type = str(item.get("type", "unknown"))
            # OneBot 标准里语音段叫 record，内部统一成 voice
            if seg_type == "record":
                seg_type = "voice"
            data = item.get("data") or {}
            out.append(Segment(seg_type, dict(data)))
        return out

    if isinstance(raw_message, str):
        return _parse_cq_string(raw_message)

    return []


def _parse_cq_string(raw: str) -> list[Segment]:
    out: list[Segment] = []
    cursor = 0
    for match in _CQ_RE.finditer(raw):
        if match.start() > cursor:
            plain = raw[cursor : match.start()]
            if plain:
                out.append(Segment("text", {"text": _unescape(plain)}))
        seg_type = match.group(1)
        if seg_type == "record":
            seg_type = "voice"
        data: dict[str, Any] = {}
        for key, value in _CQ_KV_RE.findall(match.group(2) or ""):
            data[key] = _unescape(value)
        out.append(Segment(seg_type, data))
        cursor = match.end()
    if cursor < len(raw):
        tail = raw[cursor:]
        if tail:
            out.append(Segment("text", {"text": _unescape(tail)}))
    return out


def _unescape(text: str) -> str:
    return (
        text.replace("&#91;", "[")
        .replace("&#93;", "]")
        .replace("&#44;", ",")
        .replace("&amp;", "&")
    )


def segments_to_text(segments: list[Segment]) -> str:
    """抽出纯文本，图片等非文本段折算成占位符。"""
    parts: list[str] = []
    for seg in segments:
        if seg.type == "text":
            parts.append(str(seg.data.get("text", "")))
        elif seg.type == "image":
            parts.append("[图片]")
        elif seg.type == "face":
            parts.append("[表情]")
        elif seg.type == "voice":
            parts.append("[语音]")
        elif seg.type == "video":
            parts.append("[视频]")
        elif seg.type in ("music","json","xml","file"):
            from app.companion.document_study import filename
            from app.qq.shares import from_segment
            if seg.type == "file" and filename(seg.data):
                parts.append("[文档]"+filename(seg.data))
            elif from_segment(seg):
                parts.append("[媒体分享]")
        elif seg.type == "at":
            qq = str(seg.data.get("qq", ""))
            parts.append("" if qq == "all" else "[@]")
    return "".join(parts).strip()


# 非文本段折算出来的占位符
_PLACEHOLDER_RE = re.compile(r"\[(?:图片|表情|语音|视频|媒体分享|@)\]")


def real_text(text: str) -> str:
    """去掉占位符后剩下的真实文字。

    只发一张图时 `segments_to_text` 会给出 "[图片]"——它不是用户说的话。
    如果把它当成正文，模型会看到「[图片]\\n（他发来一张截图：…）」，既啰嗦又容易误解。
    """
    return _PLACEHOLDER_RE.sub("", text or "").strip()


def collect_images(segments: list[Segment]) -> list[ImageRef]:
    images: list[ImageRef] = []
    counts: dict[int, int] = {}
    for seg in segments:
        if seg.type != "image":
            continue
        mid = seg.source_message_id
        index = counts.get(mid, 0)
        counts[mid] = index + 1
        images.append(
            ImageRef(
                file=str(seg.data.get("file", "")),
                url=str(seg.data.get("url", "")),
                summary=str(seg.data.get("summary", "")),
                source_message_id=mid, item=index,
            )
        )
    return images


def extract_reply_to(segments: list[Segment]) -> int | None:
    for seg in segments:
        if seg.type == "reply":
            try:
                return int(seg.data.get("id", 0)) or None
            except (TypeError, ValueError):
                return None
    return None
