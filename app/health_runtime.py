"""当前伴侣架构的只读证据检查，不发起模型或工具调用。"""
from __future__ import annotations

import json
from datetime import datetime
from typing import Any


def collect_current(context: Any, now: datetime) -> list[dict]:
    from app.health import _check, _count, _job, _job_check

    db = context.memory.db
    result = []
    for name, title in (("companion_life", "生活与联系心跳"), ("reminders", "约定提醒"),
                        ("adaptation_review", "相处习惯复盘"), ("continuity_review", "计划与长期摘要复盘")):
        if _job(context, name) is None:
            result.append(_job_check(None, name=name, title=title))
    # 已注册任务由公共检查呈现，避免重复行。
    rows = db.query("SELECT key,value FROM meta WHERE key LIKE 'adaptation:%' AND key NOT LIKE '%:error'")
    active = 0
    effective = 0
    failed = []
    latest = ""
    for row in rows:
        try:
            data = json.loads(row["value"])
            if not isinstance(data, dict) or "items" not in data:
                continue
            active += sum(item["status"] == "active" for item in data["items"])
            from app.memory.adaptation import AdaptationStore

            listing = AdaptationStore(db, row["key"].removeprefix("adaptation:")).listing(context.settings.data_dir)
            effective += sum(item["effective"] for item in listing["items"])
            if data.get("last_review_status") == "error":
                failed.append(data.get("last_review_reason", "复盘失败"))
            latest = max(latest, str(data.get("last_success_epoch") or ""))
        except (ValueError, KeyError, TypeError):
            failed.append("习惯档案格式异常，原记录保留")
    result.append(_check(key="habits", title="相处规则", status="warn" if failed or effective < active else "ok" if active else "unknown",
                         configured=True, actual=f"有效 {effective}/{active} 项",
                         detail="；".join(failed) if failed else "新候选确认启用，已有条目按证据维护；人工内容需确认。",
                         evidence=f"lastSuccessEpoch={latest or '—'}"))
    runs = _count(db, "SELECT COUNT(*) FROM companion_runs WHERE status='complete'")
    errors = _count(db, "SELECT COUNT(*) FROM companion_runs WHERE status='failed' AND created_at>=?",
                    (now.date().isoformat(),))
    result.append(_check(key="companion", title="角色工具回路", status="warn" if errors else "ok" if runs else "unknown",
                         configured=bool(getattr(context.settings, "companion_enabled", False)),
                         actual=f"成功 {runs} 轮", detail="按实际工具回路记录检查，尚无调用时保留未验证状态。",
                         evidence=f"todayFailures={errors}"))
    adjustments = _count(db, "SELECT COUNT(*) FROM life_adjustments WHERE status='active' AND date=?",
                         (now.date().isoformat(),))
    result.append(_check(key="adaptive_life", title="可变日程", status="ok" if adjustments else "unknown",
                         configured=True, actual=f"今日调整 {adjustments} 项",
                         detail="所有日程入口读取同一生效视图；没有调整记录表示尚未实际使用。"))
    voice = _count(db, "SELECT COUNT(*) FROM messages WHERE role='assistant' AND json_valid(meta_json)"
                       " AND json_extract(meta_json,'$.actual_channel')='voice' AND iso>=?", (now.date().isoformat(),))
    fallback = _count(db, "SELECT COUNT(*) FROM messages WHERE role='assistant' AND json_valid(meta_json)"
                          " AND COALESCE(json_extract(meta_json,'$.fallback_reason'),'')<>'' AND iso>=?", (now.date().isoformat(),))
    failures = _count(db, "SELECT COUNT(*) FROM messages WHERE role='assistant' AND json_valid(meta_json)"
                          " AND json_extract(meta_json,'$.fallback_reason') IN ('synthesis_failed','synthesis_error','voice_send_failed','unconfirmed_voice_claim')"
                          " AND iso>=?", (now.date().isoformat(),))
    text_count = _count(db, "SELECT COUNT(*) FROM messages WHERE role='assistant' AND json_valid(meta_json)"
                           " AND json_extract(meta_json,'$.actual_channel')='text' AND iso>=?", (now.date().isoformat(),))
    result.append(_check(key="delivery", title="实际消息交付", status="warn" if failures else "ok" if voice or text_count else "unknown",
                         configured=True, actual=f"语音 {voice} / 文字 {text_count}",
                         detail="以 QQ 实际交付后的渠道元数据为准。旧记录的渠道保持未知。",
                         evidence=f"今日回退 {fallback} 次，其中实际失败 {failures} 次；预热、文字偏好和冷却按正常策略处理。"))
    unknown = _count(db, "SELECT COUNT(*) FROM delivery_actions WHERE status='unknown' AND created_at>=?", (now.date().isoformat(),))
    if unknown:
        result.append(_check(key="delivery.unknown", title="发送回执", status="warn", configured=True,
                             actual=f"今日 {unknown} 条未知", detail="未知回执未自动重发，需要结合 QQ 实际收到情况核对。"))
    desktop = getattr(context, "desktop", None)
    if desktop is not None:
        try:
            data = desktop.status()
            result.append(_check(key="live2d", title="Live2D 桌宠", status="ok" if data.get("running") else "off",
                                 configured=bool(data.get("config", {}).get("visible")), actual="运行中" if data.get("running") else "未运行",
                                 detail="检查当前 Live2D 独立进程状态。"))
        except Exception:
            result.append(_check(key="live2d", title="Live2D 桌宠", status="unknown", configured=True,
                                 actual="状态未取得", detail="桌宠进程状态读取失败。"))
    return result
