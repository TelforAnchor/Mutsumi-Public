"""远期记忆压缩（GC）。

目标：活跃包超过上限时，把"很久以前、低重要度、没人再提"的普通包
合并成一条模糊印象包（`compression_level=1`），给新记忆腾位置。

纪律（见方案 §4.6）：
- `pinned`、`importance ≥ 0.8`、`hit_count ≥ 5` **一律豁免**；
- 只归档（`archived=1`），**永不删除**；冷库仍在，随时能翻出来；
- 一次最多处理 `gc_max_groups` 组，避免维护任务跑飞；
- 模型不可用/调用失败只跳过这一组，不影响其它家务。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from app.core.logging import get_logger
from app.memory import text as T
from app.memory.cluster import cluster_candidates
from app.memory.cluster import preview as cluster_preview
from app.memory.store import MemoryStore
from app.memory.usage import auto_lock_high_use

log = get_logger("memory.gc")

_JSON_FENCE = re.compile(r"```(?:json)?\s*(.*?)\s*```", re.DOTALL)

# 一条模糊包覆盖的包数范围
_MIN_GROUP = 3
_MAX_GROUP = 10

PROMPT = """你在帮一个角色整理远期记忆。下面是一组很久以前的日常记忆包。

请把它们合并成**一条模糊的印象**（像人回忆几周前的琐事那样）：
- 只保留那段时间反复出现的事情经过，感受另行整理，不写主观猜测；
- 淡忘：具体某一天说了什么、一次性的琐碎细节；
- 不要编造原文里没有的事。

只输出一个 JSON 对象：

{
  "title": "一句话标题，不超过 20 字",
  "summary": "2 到 4 句，若叶睦第一人称，像回忆",
  "tags": ["2 到 5 个短标签"],
  "importance": 0.0 到 1.0,
  "source_ids": [12, 18]
}
"""


@dataclass
class GCReport:
    triggered: bool = False
    active_before: int = 0
    candidates: int = 0
    groups: int = 0
    merged: int = 0
    archived: int = 0
    failed: int = 0
    pending: bool = False
    locked: int = 0
    preview: list[dict[str, Any]] = field(default_factory=list)
    details: list[str] = field(default_factory=list)

    def summary_line(self) -> str:
        if not self.triggered:
            return f"活跃包 {self.active_before}，未达上限"
        if self.pending:
            return f"活跃包 {self.active_before} 已超上限，等待确认后压缩"
        return (
            f"活跃包 {self.active_before} → 压缩 {self.groups} 组 / 归档 {self.archived} 条"
            f"（失败 {self.failed}）"
        )


def count_active(store: MemoryStore) -> int:
    return int(
        store.db.scalar(
            "SELECT COUNT(*) FROM episodes WHERE world_id = ? AND archived = 0"
            " AND compression_level = 0",
            (store.world_id,),
            default=0,
        )
        or 0
    )


PENDING_PREFIX = "gc:pending:"


def pending_key(world_id: str) -> str:
    return f"{PENDING_PREFIX}{world_id}"


def load_pending(store: MemoryStore) -> dict[str, Any] | None:
    raw = store.db.get_meta(pending_key(store.world_id))
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def clear_pending(store: MemoryStore) -> None:
    store.db.set_meta(pending_key(store.world_id), "")


def _save_pending(
    store: MemoryStore,
    *,
    active: int,
    limit: int,
    details: str = "",
    groups: list[dict[str, Any]] | None = None,
    storage_bytes: int = 0,
    budget_bytes: int = 0,
) -> None:
    store.db.set_meta(
        pending_key(store.world_id),
        json.dumps(
            {
                "active": active,
                "limit": limit,
                "storage_bytes": storage_bytes,
                "budget_bytes": budget_bytes,
                "groups": groups or [],
                "created_at": datetime.now().isoformat(timespec="seconds"),
                "details": details[:300],
            },
            ensure_ascii=False,
        ),
    )


def select_candidates(
    store: MemoryStore,
    *,
    after_days: int,
    limit: int = 60,
    settings: Any = None,
) -> list[dict[str, Any]]:
    """挑出可以压缩的包：远期、低重要度、未固定、且没有被频繁使用。"""
    age_days = max(1, int(getattr(settings, "gc_min_age_days", 30) or 30), int(after_days))
    idle_days = max(1, int(getattr(settings, "gc_min_idle_days", 14) or 14))
    retrieved = max(1, int(getattr(settings, "gc_lock_retrieved_threshold", 30) or 30))
    injected = max(1, int(getattr(settings, "gc_lock_injected_threshold", 10) or 10))
    used = max(1, int(getattr(settings, "gc_lock_used_threshold", 3) or 3))
    n = datetime.now()
    cutoff = (n - timedelta(days=age_days)).isoformat(timespec="seconds")
    idle_cutoff = (n - timedelta(days=idle_days)).isoformat(timespec="seconds")
    rows = store.db.query(
        "SELECT id, title, summary, thoughts, tags_json, importance, hit_count, created_at,"
        " embedding, people_json, content_link_ids, event_elements"
        " FROM episodes WHERE world_id = ? AND archived = 0 AND compression_level = 0"
        " AND pinned = 0 AND importance < 0.8 AND created_at < ?"
        " AND COALESCE(retrieved_count, 0) < ? AND hit_count < ?"
        " AND COALESCE(injected_count, 0) < ? AND COALESCE(used_count, 0) < ?"
        " AND (last_injected_at IS NULL OR last_injected_at < ?)"
        " AND (last_hit_at IS NULL OR last_hit_at < ?)"
        " ORDER BY created_at ASC, id ASC LIMIT ?",
        (store.world_id, cutoff, retrieved, retrieved, injected, used, idle_cutoff, idle_cutoff, limit),
    )
    return [dict(row) for row in rows]


def _groups(candidates: list[dict[str, Any]], *, max_groups: int) -> list[list[dict[str, Any]]]:
    """按第一个标签贪心分组；没有标签的按时间相邻凑组。"""
    buckets: dict[str, list[dict[str, Any]]] = {}
    leftovers: list[dict[str, Any]] = []
    for row in candidates:
        try:
            tags = json.loads(row["tags_json"] or "[]")
        except (TypeError, ValueError):
            tags = []
        key = str(tags[0]) if isinstance(tags, list) and tags else ""
        if key:
            buckets.setdefault(key, []).append(row)
        else:
            leftovers.append(row)

    groups = [items for items in buckets.values() if len(items) >= _MIN_GROUP]
    groups.sort(key=len, reverse=True)
    if len(leftovers) >= _MIN_GROUP:
        groups.append(leftovers)

    return [group[:_MAX_GROUP] for group in groups[: max(1, max_groups)]]


def _extract_json(raw: str) -> dict[str, Any] | None:
    text = (raw or "").strip()
    fenced = _JSON_FENCE.search(text)
    if fenced:
        text = fenced.group(1).strip()
    try:
        value = json.loads(text)
    except ValueError:
        start, end = text.find("{"), text.rfind("}")
        if start < 0 or end <= start:
            return None
        try:
            value = json.loads(text[start : end + 1])
        except ValueError:
            return None
    return value if isinstance(value, dict) else None


async def run_gc(
    store: MemoryStore,
    models: Any,
    settings: Any,
    *,
    max_active: int | None = None,
    confirmed: bool = False,
) -> GCReport:
    report = GCReport()
    report.active_before = count_active(store)
    report.locked = auto_lock_high_use(store, settings)
    limit = max_active
    if limit is None:
        limit = int(getattr(settings, "max_active_packets", 300))
    budget_gb = int(getattr(settings, "memory_storage_budget_gb", 0) or 0)
    budget_bytes = budget_gb * 1024**3 if budget_gb > 0 else 0
    try:
        storage_bytes = int(store.db.path.stat().st_size)
    except OSError:
        storage_bytes = 0
    fuzzy_count = int(
        store.db.scalar(
            "SELECT COUNT(*) FROM episodes WHERE world_id = ? AND archived = 0"
            " AND compression_level > 0",
            (store.world_id,),
            default=0,
        )
        or 0
    )
    fuzzy_limit = int(getattr(settings, "max_fuzzy_packets", 20000) or 20000)
    storage_over = budget_bytes > 0 and storage_bytes >= budget_bytes
    packet_over = budget_bytes <= 0 and report.active_before > limit
    fuzzy_over = fuzzy_count >= fuzzy_limit
    if not (storage_over or packet_over or fuzzy_over):
        clear_pending(store)
        return report

    report.triggered = True
    age_days = max(
        int(getattr(settings, "packet_gc_after_days", 30) or 30),
        int(getattr(settings, "gc_min_age_days", 30) or 30),
    )
    max_groups = int(getattr(settings, "gc_max_groups", 3) or 3)
    candidates = select_candidates(store, after_days=age_days, settings=settings)
    report.candidates = len(candidates)
    groups = cluster_candidates(candidates, max_size=10, max_groups=max_groups)
    if not groups:
        groups = _groups(candidates, max_groups=max_groups)
    report.groups = len(groups)
    report.preview = cluster_preview(groups)

    if not confirmed:
        if groups:
            report.pending = True
            _save_pending(
                store,
                active=report.active_before,
                limit=limit,
                groups=report.preview,
                storage_bytes=storage_bytes,
                budget_bytes=budget_bytes,
                details="按语义聚类生成预览；确认前不调用模型、不归档任何包",
            )
            report.details.append("等待确认后按组重读归纳；确认前继续保存新包")
        else:
            report.details.append("超过预算，但没有可安全压缩的远期低价值包")
        return report

    if not groups:
        clear_pending(store)
        return report
    if not models.is_available("summarize"):
        report.failed += 1
        report.details.append("归纳模型不可用，跳过压缩；保留原包与待确认状态")
        return report

    for group in groups:
        payload = await _ask_model(models, group)
        if payload is None:
            report.failed += 1
            continue
        try:
            with store.db.write():
                _persist_group(store, group, payload)
        except Exception:  # noqa: BLE001 - 单组失败不影响其他组
            log.warning("压缩一组记忆失败", exc_info=True)
            report.failed += 1
            continue
        report.merged += 1
        report.archived += len(group)

    if not report.failed:
        clear_pending(store)
    log.info("记忆 GC: %s", report.summary_line())
    return report


async def _ask_model(models: Any, group: list[dict[str, Any]]) -> dict[str, Any] | None:
    lines = [
        f"- id={row['id']} （{str(row['created_at'])[:10]}）{row['title']}："
        f"{T.truncate(str(row['summary']), 260)}"
        f"；标签：{','.join(json.loads(row.get('tags_json') or '[]'))[:160]}"
        for row in group
    ]
    messages = [
        {"role": "system", "content": PROMPT},
        {"role": "user", "content": "记忆包：\n" + "\n".join(lines)},
    ]
    try:
        result = await models.chat("summarize", messages, json_mode=True, temperature=0.3)
    except Exception:
        log.warning("压缩记忆时模型调用失败", exc_info=True)
        return None
    payload = _extract_json(result.text)
    if not payload or not str(payload.get("summary") or "").strip():
        return None
    from app.memory.experience import clean, compose

    notes = [{"id": int(row["id"]), "at": row["created_at"], "note": note}
             for row in group if (note := clean(row.get("thoughts")))]
    payload["thoughts"] = await compose(models, str(payload["summary"])[:800], notes, retrospective=True)
    return payload


def _persist_group(
    store: MemoryStore, group: list[dict[str, Any]], payload: dict[str, Any]
) -> int:
    """写一条模糊包，并把原包归档（不删除）。"""
    tags: list[str] = []
    for row in group:
        try:
            value = json.loads(row["tags_json"] or "[]")
        except (TypeError, ValueError):
            continue
        if isinstance(value, list):
            tags.extend(str(item) for item in value)
    merged_tags = list(dict.fromkeys(tags))[:6]

    expected = {int(row["id"]) for row in group}
    raw_sources = payload.get("source_ids")
    if not isinstance(raw_sources, list):
        raise ValueError("压缩结果缺少 source_ids")
    try:
        sources = {int(item) for item in raw_sources}
    except (TypeError, ValueError) as exc:
        raise ValueError("source_ids 不是整数列表") from exc
    if sources != expected:
        raise ValueError(f"source_ids 与输入组不一致: {sources} != {expected}")

    extra_tags = payload.get("tags")
    if isinstance(extra_tags, list):
        merged_tags = list(dict.fromkeys([*merged_tags, *[str(tag) for tag in extra_tags if str(tag).strip()]]))[:8]

    importance = payload.get("importance")
    try:
        score = max(0.0, min(1.0, float(importance)))
    except (TypeError, ValueError):
        score = 0.4

    day = str(group[0]["created_at"])[:10]
    first = group[0]
    last = group[-1]
    new_id = store.add_episode(
        day=day,
        time_of_day="",
        title=T.truncate(str(payload.get("title") or "一段模糊的日常"), 60),
        summary=T.truncate(str(payload.get("summary") or ""), 800),
        thoughts=str(payload.get("thoughts") or ""),
        importance=score,
        tags=merged_tags,
        source="gc",
        compression_level=1,
        event_elements={
            "time": f"{first['created_at'][:10]} ~ {last['created_at'][:10]}",
            "location": "",
            "people": ["用户", "若叶睦"],
            "keywords": merged_tags,
        },
        unresolved=[],
        quotes=[],
    )
    ids = [int(row["id"]) for row in group]
    store.db.execute(
        "UPDATE episodes SET content_link_ids = ? WHERE id = ?",
        (json.dumps(ids), new_id),
    )
    for row in group:
        store.db.execute(
            "UPDATE episodes SET archived = 1 WHERE id = ?", (int(row["id"]),)
        )
    store.db.bump_revision()
    return new_id
