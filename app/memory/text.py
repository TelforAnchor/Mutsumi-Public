"""记忆层的文本处理：检索词元、去重指纹、时间格式化。

集中放这里，是为了让「怎么切词」这件事只有一处实现——存储和检索必须用
完全相同的规则，否则索引会悄悄失配。
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from datetime import datetime, tzinfo

def string_list(raw: str | bytes | None) -> list[str]:
    """Read JSON lists shared by memory, schedule and admin records."""
    try:
        value = json.loads(raw or "[]")
    except (TypeError, ValueError):
        return []
    return [str(item) for item in value] if isinstance(value, list) else []


_WS = re.compile(r"\s+")
_PUNCT = re.compile(r"[^\w\u4e00-\u9fff\u3040-\u30ff]+")


def normalize(text: str) -> str:
    """归一化：全角转半角、压缩空白、去掉首尾标点噪声。"""
    if not text:
        return ""
    text = unicodedata.normalize("NFKC", text)
    text = _WS.sub(" ", text)
    return text.strip()


def _is_cjk(char: str) -> bool:
    return "\u4e00" <= char <= "\u9fff" or "\u3040" <= char <= "\u30ff"


def tokens(text: str) -> str:
    """把文本切成检索词元字符串。

    CJK 连续段按字切 bigram（"今天下雨" -> "今天 天下 下雨"），ASCII 单词整体保留
    并小写化。这样「两个字的中文查询」也能命中——SQLite 自带的 trigram 分词器要求
    查询至少 3 个字符，中文短词会全部落空。

    孤立的单个 CJK 字不生成词元：它构不成 bigram，放进索引只会白占空间，
    这类查询交给 LIKE 兜底（见 `match_expression`）。
    """
    text = normalize(text)
    if not text:
        return ""

    # 先分段：连续 CJK 一段，连续 ASCII 单词一段，其余（标点/空白）丢弃
    segments: list[tuple[str, str]] = []
    run: list[str] = []
    word: list[str] = []

    def flush_run() -> None:
        if run:
            segments.append(("cjk", "".join(run)))
            run.clear()

    def flush_word() -> None:
        if word:
            value = "".join(word).lower()
            if len(value) > 1:
                segments.append(("ascii", value))
            word.clear()

    for char in text:
        if _is_cjk(char):
            flush_word()
            run.append(char)
        elif char.isascii() and (char.isalnum() or char in "_+#"):
            flush_run()
            word.append(char)
        else:
            flush_run()
            flush_word()
    flush_run()
    flush_word()

    grams: list[str] = []
    for kind, value in segments:
        if kind == "ascii":
            grams.append(value)
        elif len(value) >= 2:
            grams.extend(value[index : index + 2] for index in range(len(value) - 1))
    return " ".join(grams)


def match_expression(query: str) -> str:
    """把查询转成 FTS5 MATCH 表达式。返回空串表示需要走 LIKE 兜底。

    查询里如果只有单个 CJK 字（构不成 bigram），FTS 索引里不可能有对应词元，
    必须退回 LIKE。
    """
    token_string = tokens(query)
    if not token_string:
        return ""
    grams = token_string.split()
    if all(len(gram) == 1 for gram in grams):
        return ""
    return " OR ".join(f'"{gram}"' for gram in grams)


def fingerprint(text: str) -> str:
    """事实去重指纹：去掉标点与空白后取 sha1。"""
    normalized = _PUNCT.sub("", normalize(text))
    return hashlib.sha1(normalized.encode("utf-8")).hexdigest()[:32]


def new_id(prefix: str) -> str:
    """短随机 ID，带可读前缀（claim_xxx / ev_xxx）。"""
    import secrets

    return f"{prefix}_{secrets.token_hex(10)}"


def now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def to_epoch(iso: str, tz: tzinfo | None = None) -> float:
    """ISO 字符串 → Unix 时间戳。

    **一定要传 tz。** 不带时区的字符串在 `.timestamp()` 里会被当成"进程本地时区"，
    而这个项目的本地时区取决于运行环境（沙箱、服务、计划任务各不一样），
    曾经因此让整批导入的记忆整整差了 8 小时。
    """
    if not iso:
        return 0.0
    try:
        value = datetime.fromisoformat(str(iso))
    except (TypeError, ValueError):
        return 0.0
    if value.tzinfo is None and tz is not None:
        value = value.replace(tzinfo=tz)
    return value.timestamp()


def truncate(text: str, limit: int, suffix: str = "…") -> str:
    text = text.strip()
    if len(text) <= limit:
        return text
    return text[: max(0, limit - len(suffix))] + suffix
