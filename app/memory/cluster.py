"""记忆包语义聚类。

只做“候选如何分组”，不调用 LLM。优先使用已有 embedding，其次使用
全部标签、people、关键词、内容链和时间接近程度，不再只看 tags[0]。
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

import numpy as np

# 这些标签太泛，不能单独证明两段记忆属于同一件事
GENERIC_TAGS = {
    "日常", "聊天", "对话", "线上私聊", "用户", "若叶睦", "小睦", "记忆",
    "日常聊天", "闲聊", "问候", "生活", "普通",
}


def _json_list(raw: Any) -> list[str]:
    try:
        value = json.loads(str(raw or "[]"))
    except (TypeError, ValueError):
        return []
    return [str(item) for item in value] if isinstance(value, list) else []


def _tags(row: dict[str, Any]) -> set[str]:
    return {tag for tag in _json_list(row.get("tags_json")) if tag and tag not in GENERIC_TAGS}


def _people(row: dict[str, Any]) -> set[str]:
    return {person for person in _json_list(row.get("people_json")) if person and person not in {"用户", "若叶睦", "小睦"}}


def _keywords(row: dict[str, Any]) -> set[str]:
    try:
        value = json.loads(str(row.get("event_elements") or "{}"))
    except (TypeError, ValueError):
        return set()
    if not isinstance(value, dict):
        return set()
    words = value.get("keywords")
    return {str(word) for word in words if str(word) and str(word) not in GENERIC_TAGS} if isinstance(words, list) else set()


def _vector(raw: Any) -> np.ndarray | None:
    if raw is None:
        return None
    if isinstance(raw, np.ndarray):
        vector = raw.astype(np.float32, copy=False)
    elif isinstance(raw, bytes | bytearray | memoryview):
        data = bytes(raw)
        if not data or len(data) % 4:
            return None
        vector = np.frombuffer(data, dtype=np.float32)
    else:
        return None
    if vector.size < 8 or not np.all(np.isfinite(vector)):
        return None
    return vector


def _cosine(a: np.ndarray, b: np.ndarray) -> float:
    if a.size != b.size:
        return 0.0
    denom = float(np.linalg.norm(a) * np.linalg.norm(b))
    if denom <= 0:
        return 0.0
    return float(np.dot(a, b) / denom)


def _jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def _days_apart(a: str, b: str) -> float:
    try:
        da = datetime.fromisoformat(str(a)[:19])
        db = datetime.fromisoformat(str(b)[:19])
        return abs((da - db).total_seconds()) / 86400
    except (TypeError, ValueError):
        return 999.0


def _pair_score(a: dict[str, Any], b: dict[str, Any]) -> tuple[float, float]:
    """返回 (综合相似度, embedding 相似度)。"""
    tags = _jaccard(_tags(a), _tags(b))
    keywords = _jaccard(_keywords(a), _keywords(b))
    people = _jaccard(_people(a), _people(b))
    links = 1.0 if int(b.get("id", 0)) in {
        int(item) for item in _json_list(a.get("content_link_ids"))
    } or int(a.get("id", 0)) in {
        int(item) for item in _json_list(b.get("content_link_ids"))
    } else 0.0
    temporal = max(0.0, 1.0 - _days_apart(a.get("created_at", ""), b.get("created_at", "")) / 30.0)
    va, vb = _vector(a.get("embedding")), _vector(b.get("embedding"))
    cosine = _cosine(va, vb) if va is not None and vb is not None else 0.0
    structured = 0.35 * tags + 0.25 * keywords + 0.15 * people + 0.15 * links + 0.10 * temporal
    if va is not None and vb is not None:
        score = 0.65 * cosine + structured
    else:
        score = 0.75 * structured + 0.25 * temporal
    return score, cosine


def _should_join(a: dict[str, Any], b: dict[str, Any]) -> bool:
    score, cosine = _pair_score(a, b)
    shared_tags = _tags(a) & _tags(b)
    shared_keywords = _keywords(a) & _keywords(b)
    if cosine >= 0.82:
        return True
    # 没有 embedding 时，至少要有明确的共同主题，且时间不能隔太久，
    # 避免把所有“黄瓜”话题跨几个月揉成一组。
    if (shared_tags or shared_keywords) and _days_apart(
        a.get("created_at", ""), b.get("created_at", "")
    ) <= 14:
        return True
    return bool(
        (score >= 0.62 and (shared_tags or shared_keywords))
        or (cosine >= 0.70 and (shared_tags or shared_keywords))
    )


def cluster_candidates(
    candidates: list[dict[str, Any]], *, max_size: int = 10, max_groups: int = 3
) -> list[list[dict[str, Any]]]:
    """按语义相似度做连通分量；不足 3 条不组，过大的簇按时间切开。"""
    if len(candidates) < 3:
        return []
    parent = list(range(len(candidates)))

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    for i in range(len(candidates)):
        for j in range(i + 1, len(candidates)):
            if _should_join(candidates[i], candidates[j]):
                union(i, j)

    buckets: dict[int, list[dict[str, Any]]] = {}
    for i, row in enumerate(candidates):
        buckets.setdefault(find(i), []).append(row)

    groups: list[list[dict[str, Any]]] = []
    for rows in buckets.values():
        if len(rows) < 3:
            continue
        rows.sort(key=lambda row: str(row.get("created_at") or ""))
        for start in range(0, len(rows), max(1, max_size)):
            chunk = rows[start : start + max_size]
            if len(chunk) >= 3:
                groups.append(chunk)
    groups.sort(key=len, reverse=True)
    return groups[: max(1, max_groups)]


def preview(groups: list[list[dict[str, Any]]]) -> list[dict[str, Any]]:
    return [
        {
            "ids": [int(row["id"]) for row in group],
            "titles": [str(row.get("title") or "") for row in group],
            "size": len(group),
        }
        for group in groups
    ]
