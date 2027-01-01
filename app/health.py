"""运行健康监测：看「配置说能用」以外的东西。

用户要的不是运行总时长，而是：
  - 哪些功能真的在跑；
  - 哪些只是配置打开/代码存在，但最近没有任何实际调用；
  - 哪些已经失败或进程根本不在。

这里的原则：**只根据可观察证据判定**。没有证据就标成“未验证/无实际调用”，
不把 `enabled=True` 当成“正在运行”。所有检查都不主动花 API 钱、不发消息。
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

from app import monitor

Status = str  # ok / warn / fail / off / unknown


def _parse(stamp: Any) -> datetime | None:
    if not stamp:
        return None
    try:
        from app.life.time import local_time

        return local_time(datetime.fromisoformat(str(stamp)))
    except (TypeError, ValueError):
        return None


def _age_hours(stamp: Any, now: datetime) -> float | None:
    moment = _parse(stamp)
    if moment is None:
        return None
    return max(0.0, (now - moment).total_seconds() / 3600.0)


def _last_value(db: Any, sql: str, params: tuple[Any, ...] = ()) -> str:
    try:
        row = db.query_one(sql, params)
    except Exception:  # noqa: BLE001 - 健康检查不能因为一条查询挂掉
        return ""
    if row is None:
        return ""
    value = row[0] if not hasattr(row, "keys") else next(iter(dict(row).values()), "")
    return str(value or "")


def _count(db: Any, sql: str, params: tuple[Any, ...] = ()) -> int:
    try:
        return int(db.scalar(sql, params, default=0) or 0)
    except Exception:  # noqa: BLE001
        return 0


def _meta_time(db: Any, key: str) -> str:
    try:
        return str(db.get_meta(key) or "")
    except Exception:  # noqa: BLE001
        return ""


def _check(
    *,
    key: str,
    title: str,
    status: Status,
    configured: bool,
    actual: str,
    detail: str,
    evidence: str = "",
    action: str = "",
) -> dict[str, Any]:
    return {
        "key": key,
        "title": title,
        "status": status,
        "configured": configured,
        "actual": actual,
        "detail": detail,
        "evidence": evidence,
        "action": action,
    }


def _job(context: Any, name: str) -> dict[str, Any] | None:
    try:
        for item in context.memory.scheduler.status():
            if item.get("name") == name:
                return item
    except Exception:  # noqa: BLE001
        return None
    return None


def _job_check(job: dict[str, Any] | None, *, name: str, title: str) -> dict[str, Any]:
    if job is None:
        return _check(
            key=f"job.{name}",
            title=title,
            status="fail",
            configured=True,
            actual="未注册",
            detail="定时任务没有出现在调度器里，不会运行。",
        )
    if not job.get("scheduled"):
        return _check(
            key=f"job.{name}",
            title=title,
            status="fail",
            configured=True,
            actual="无循环",
            detail="任务已注册，但没有实际的 asyncio 循环在跑。",
            evidence=f"runs={job.get('runs')} / next={job.get('nextRun')}",
        )
    if job.get("running"):
        return _check(
            key=f"job.{name}",
            title=title,
            status="ok",
            configured=True,
            actual="执行中",
            detail="任务当前正在执行。",
            evidence=f"runs={job.get('runs')}",
        )
    if job.get("lastError"):
        return _check(
            key=f"job.{name}",
            title=title,
            status="warn",
            configured=True,
            actual="最近失败",
            detail=str(job.get("lastError"))[:300],
            evidence=f"runs={job.get('runs')} / failures={job.get('failures')}",
        )
    if int(job.get("runs") or 0) == 0:
        schedule = str(job.get("schedule") or "")
        if schedule.startswith("每天"):
            return _check(
                key=f"job.{name}",
                title=title,
                status="unknown",
                configured=True,
                actual="等待计划时间",
                detail="循环已建立，但还没到首次每日计划时间；这是未验证，不是失败。",
                evidence=f"schedule={schedule} / next={job.get('nextRun')}",
            )
        return _check(
            key=f"job.{name}",
            title=title,
            status="unknown",
            configured=True,
            actual="等待首次运行",
            detail="循环已建立，但启动后还没有跑过一轮；这是未验证，不是失败。",
            evidence=f"next={job.get('nextRun')}",
        )
    return _check(
        key=f"job.{name}",
        title=title,
        status="ok",
        configured=True,
        actual="有运行记录",
        detail="定时任务有实际执行记录。",
        evidence=f"runs={job.get('runs')} / failures={job.get('failures')} / last={job.get('lastFinished')}",
    )


def _consolidation_check(context: Any, now: datetime) -> dict[str, Any]:
    from app.life.time import local_time

    now = local_time(now)
    db = context.memory.db
    counts = db.query("SELECT world_id,COUNT(*) AS n FROM messages WHERE consolidated=0"
                      " AND role IN ('user','assistant') GROUP BY world_id")
    pending = sum(row['n'] for row in counts)
    threshold = getattr(context.settings, 'consolidate_min_messages', 8)
    ready = any(row['n'] >= threshold for row in counts)
    errors = []
    observed = False
    for row in counts:
        try:
            record = json.loads(db.get_meta(f"consolidation:{row['world_id']}:status") or '{}')
            if isinstance(record, dict) and record:
                observed = True
                if record.get('error'):
                    errors.append(f"{row['world_id']}: {record['error']}")
        except (TypeError, ValueError):
            errors.append('归纳状态记录格式异常')
    last_chat = _last_value(db, "SELECT MAX(created_at) FROM episodes WHERE source='compression'")
    last_screen = _last_value(db, "SELECT MAX(created_at) FROM episodes WHERE source='screen'")
    job = _job(context, 'consolidate')
    if job and not job.get('scheduled'):
        status, actual, detail = 'fail', '归纳任务未循环', '未归纳消息会一直堆积。'
    elif errors or (ready and not observed and job and job.get('lastError')):
        status, actual = 'fail', '聊天归纳失败'
        detail = '；'.join(errors) if errors else str(job['lastError'])
    elif ready and (_age_hours(last_chat, now) is None or _age_hours(last_chat, now) > 2):
        status, actual, detail = 'warn', '聊天归纳有积压', f'有 {pending} 条待归纳消息，聊天记忆尚未写入或超过两小时未更新。'
    else:
        status = 'ok' if last_chat else 'unknown'
        actual = '有聊天归纳记录' if last_chat else '等待聊天归纳'
        detail = f'待归纳 {pending} 条。读屏记忆独立计入，不能作为聊天归纳成功的证据。'
    return _check(key='memory.consolidation', title='记忆归纳', status=status, configured=True,
                  actual=actual, detail=detail[:1200],
                  evidence=f"pendingMessages={pending} / lastChatEpisode={last_chat or '—'} / lastScreenEpisode={last_screen or '—'}")


def _check_connection(context, db, checks):
    # ------------------------------------------------------------ 基础链路
    try:
        onebot = context.client.stats()
    except Exception:  # noqa: BLE001
        onebot = {}
    connected = bool(getattr(context.client, "connected", False))
    qq = getattr(context.settings, "qq_channel_enabled", True)
    checks.append(_check(
        key="onebot", title="QQ / OneBot 连接", configured=qq,
        status=("ok" if connected else "fail") if qq else "off",
        actual=("已连接" if connected else "未连接") if qq else "已关闭",
        detail=("反向 WS 已接入。" if connected else "QQ 暂时无法收发。") if qq else "伴侣客户端独立收发。",
        evidence=f"events={onebot.get('eventCounts') or {}}" if qq else "",
        action="检查 NapCat 登录和反向连接。" if qq and not connected else "",
    ))

    jobs: list[dict[str, Any]] = []
    try:
        jobs = list(context.memory.scheduler.status())
    except Exception:  # noqa: BLE001
        jobs = []
    unscheduled = [item for item in jobs if not item.get("scheduled")]
    failed_jobs = [item for item in jobs if item.get("lastError")]
    checks.append(
        _check(
            key="scheduler",
            title="定时任务循环",
            status="fail" if unscheduled else ("warn" if failed_jobs else "ok"),
            configured=True,
            actual=f"{len(jobs) - len(unscheduled)}/{len(jobs)} 有循环",
            detail=(
                "没有循环的任务："
                + "、".join(str(item.get("name")) for item in unscheduled)
                if unscheduled
                else ("最近有任务失败：" + "、".join(str(item.get("name")) for item in failed_jobs) if failed_jobs else "所有注册任务都有实际循环。")
            ),
            evidence=f"jobs={len(jobs)} / failed={len(failed_jobs)}",
        )
    )
    checks.extend(
        _job_check(item, name=str(item.get("name") or ""), title=str(item.get("title") or ""))
        for item in jobs
    )

    try:
        db.query_one("SELECT 1 AS ok")
        checks.append(
            _check(
                key="database",
                title="记忆数据库",
                status="ok",
                configured=True,
                actual="可读写",
                detail="SQLite 可读；写入由消息/记忆计数间接验证。",
                evidence=f"messages={_count(db, 'SELECT COUNT(*) FROM messages')} / episodes={_count(db, 'SELECT COUNT(*) FROM episodes')}",
            )
        )
    except Exception as exc:  # noqa: BLE001
        checks.append(
            _check(
                key="database",
                title="记忆数据库",
                status="fail",
                configured=True,
                actual="不可读",
                detail=f"{type(exc).__name__}: {exc}",
            )
        )
    return jobs, connected


def _check_model(context, moment, db, checks):
    # ------------------------------------------------------------ 模型
    try:
        chat_slot = context.models.slot("chat")
        chat_configured = bool(chat_slot.configured)
        usage = context.models.usage.snapshot()
        calls = int(usage.get("calls") or 0)
        errors = int(usage.get("errors") or 0)
        last_assistant = _last_value(
            db, "SELECT MAX(iso) FROM messages WHERE role = 'assistant'"
        )
        age = _age_hours(last_assistant, moment)
        if not chat_configured:
            status, actual = "fail", "未配置"
            detail = "chat 槽位缺 API Key/model，机器人不会回复。"
        elif calls == 0 and age is None:
            status, actual = "warn", "尚未实际调用"
            detail = "模型配置存在，但今天没有成功调用记录，也没有历史助手消息；不能算“已验证”。"
        elif errors and calls == 0:
            status, actual = "fail", "只有失败"
            detail = "今天有模型错误，但没有成功调用。"
        else:
            status, actual = "ok", "有实际调用"
            detail = "有成功的模型调用/历史回复。"
        checks.append(
            _check(
                key="llm.chat",
                title="角色模型",
                status=status,
                configured=chat_configured,
                actual=actual,
                detail=detail,
                evidence=f"model={chat_slot.model or '—'} / todayCalls={calls} / errors={errors} / lastAssistant={last_assistant or '—'}",
            )
        )
    except Exception as exc:  # noqa: BLE001
        checks.append(
            _check(
                key="llm.chat",
                title="角色模型",
                status="unknown",
                configured=False,
                actual="检查失败",
                detail=f"{type(exc).__name__}: {exc}",
            )
        )

    try:
        embed_slot = context.models.slot("embedding")
        vectors = _count(db, "SELECT COUNT(*) FROM episodes WHERE embedding IS NOT NULL")
        if not embed_slot.configured:
            status, actual, detail = "off", "未配置", "向量槽位未配置，记忆检索会退化为关键词。"
        elif vectors == 0:
            status, actual, detail = "warn", "无向量", "向量模型配置存在，但库里没有已生成向量的情景记忆。"
        else:
            status, actual, detail = "ok", "有向量", "已有情景向量，语义召回可用。"
        checks.append(
            _check(
                key="llm.embedding",
                title="向量召回",
                status=status,
                configured=embed_slot.configured,
                actual=actual,
                detail=detail,
                evidence=f"model={embed_slot.model or '—'} / episodeVectors={vectors}",
            )
        )
    except Exception as exc:  # noqa: BLE001
        checks.append(
            _check(
                key="llm.embedding",
                title="向量召回",
                status="unknown",
                configured=False,
                actual="检查失败",
                detail=f"{type(exc).__name__}: {exc}",
            )
        )


def _check_memory(context, moment, db, checks):
    # ------------------------------------------------------------ 记忆
    checks.append(_consolidation_check(context, moment))

    backup_at = _meta_time(db, "last_backup_at")
    backup_job = _job(context, "backup")
    if backup_job and not backup_job.get("scheduled"):
        status, actual, detail = "fail", "备份任务未循环", "定时备份不会发生。"
    elif not backup_at:
        status, actual, detail = "warn", "无备份记录", "没有可验证的备份完成时间。"
    else:
        status, actual, detail = "ok", "有备份记录", "至少有一次备份完成。"
    checks.append(
        _check(
            key="memory.backup",
            title="自动备份",
            status=status,
            configured=True,
            actual=actual,
            detail=detail,
            evidence=f"lastBackup={backup_at or '—'}",
        )
    )


def _check_voice(context, db, checks):
    # ------------------------------------------------------------ 语音
    try:
        tts = context.tts.status()
        enabled = bool(tts.get("enabled"))
        port_open = bool(tts.get("portOpen"))
        stats = tts.get("stats") or {}
        sent = _count(db, "SELECT COUNT(*) FROM feature_daily WHERE feature = 'voice_sent'")
        failed = _count(db, "SELECT COUNT(*) FROM feature_daily WHERE feature = 'voice_failed'")
        on_demand = bool(getattr(context.settings, "tts_on_demand", False))
        if not enabled:
            status, actual, detail = "off", "已关闭", "语音开关关闭。"
        elif not port_open and on_demand:
            if sent or int(stats.get("ok") or 0):
                status, actual, detail = "ok", "按需启动", "服务空闲时会停止，需要语音时自动拉起；已有成功合成记录。"
            else:
                status, actual, detail = "unknown", "未验证", "按需启动模式，当前空闲未运行；还没有成功合成记录。"
        elif not port_open:
            status, actual, detail = "fail", "端口不通", "TTS 配置开启，但 9880 端口不通，合成一定失败。"
        elif sent == 0 and int(stats.get("ok") or 0) == 0:
            status, actual, detail = "warn", "未实际合成", "服务在运行，但启动后没有成功合成记录。"
        elif failed and sent == 0:
            status, actual, detail = "fail", "只有失败", "有语音失败记录，没有成功发送记录。"
        else:
            status, actual, detail = "ok", "有语音记录", "服务端口可用，且有成功/发送记录。"
        checks.append(
            _check(
                key="voice.tts",
                title="语音合成 TTS",
                status=status,
                configured=enabled,
                actual=actual,
                detail=detail,
                evidence=f"port={tts.get('port')} / ok={stats.get('ok')} / failed={stats.get('failed')} / sent={sent} / failedEvents={failed}",
            )
        )
    except Exception as exc:  # noqa: BLE001
        checks.append(
            _check(
                key="voice.tts",
                title="语音合成 TTS",
                status="unknown",
                configured=False,
                actual="检查失败",
                detail=f"{type(exc).__name__}: {exc}",
            )
        )

    try:
        asr = context.asr.status()
        enabled = bool(asr.get("enabled"))
        available = bool(asr.get("available"))
        worker = bool(asr.get("worker"))
        voice_messages = _count(db, "SELECT COUNT(*) FROM messages WHERE content LIKE '%语音%'")
        if getattr(context.settings, "voice_cloud_only", False):
            from app.companion.voice_input import cloud_configured, cloud_model
            enabled = context.settings.companion_voice_enabled
            configured = cloud_configured(context.settings)
            status = "off" if not enabled else "ok" if configured else "fail"
            actual = "已关闭" if not enabled else "云端已配置" if configured else "缺少转写接口"
            detail = f"{cloud_model(context.settings)} · 专用 ASR 使用 Token Plan，Omni 按量计费。仅检查配置，不代表已完成识别。"
        elif not enabled:
            status, actual, detail = "off", "已关闭", "ASR 开关关闭。"
        elif not available:
            status, actual, detail = "fail", "不可用", "ASR 配置开启，但 worker/模型/脚本未就绪。"
        elif not worker:
            status, actual, detail = "warn", "worker 未运行", "ASR 可用，但当前没有常驻 worker。"
        elif voice_messages == 0:
            status, actual, detail = "warn", "无转写证据", "worker 活着，但消息里没有语音转写记录；不能算已验证。"
        else:
            status, actual, detail = "ok", "有转写证据", "至少有一条语音消息记录，worker 也在运行。"
        checks.append(
            _check(
                key="voice.asr",
                title="语音转写 ASR",
                status=status,
                configured=enabled,
                actual=actual,
                detail=detail,
                evidence=f"worker={worker} / voiceMessages={voice_messages} / python={asr.get('python')} / lastError={asr.get('lastError') or '—'}",
            )
        )
    except Exception as exc:  # noqa: BLE001
        checks.append(
            _check(
                key="voice.asr",
                title="语音转写 ASR",
                status="unknown",
                configured=False,
                actual="检查失败",
                detail=f"{type(exc).__name__}: {exc}",
            )
        )

    try:
        tags = context.audio_tags.status()
        enabled = bool(tags.get("enabled"))
        available = bool(tags.get("available"))
        if not enabled:
            status, actual, detail = "off", "已关闭", "音频标签开关关闭。"
        elif not available:
            status, actual, detail = "warn", "不可用", "音频标签配置开启，但 worker/模型/脚本未就绪。"
        else:
            status, actual, detail = "warn", "无实际调用证据", "worker 可用，但目前没有独立的成功标签计数；只能算“可能可用”。"
        checks.append(
            _check(
                key="audio.tags",
                title="音频标签",
                status=status,
                configured=enabled,
                actual=actual,
                detail=detail,
                evidence=f"available={available} / lastError={tags.get('lastError') or '—'}",
            )
        )
    except Exception as exc:  # noqa: BLE001
        checks.append(
            _check(
                key="audio.tags",
                title="音频标签",
                status="unknown",
                configured=False,
                actual="检查失败",
                detail=f"{type(exc).__name__}: {exc}",
            )
        )


def _check_media(context, moment, db, checks):
    # ------------------------------------------------------------ 视觉/屏幕/媒体/视频
    try:
        vision = context.vision.snapshot()
        enabled = bool(vision.get("enabled"))
        available = bool(vision.get("available"))
        stats = {key: int(vision.get(key) or 0) for key in ("described", "cached", "failed", "skipped")}
        if not enabled:
            status, actual, detail = "off", "已关闭", "识图开关关闭。"
        elif not available:
            status, actual, detail = "fail", "不可用", "识图配置开启，但视觉模型槽位不可用。"
        elif stats["described"] == 0:
            status, actual, detail = "warn", "未实际识图", "视觉模型可用，但启动后没有成功识图的记录。"
        else:
            status, actual, detail = "ok", "有识图记录", "至少成功识图过一次。"
        checks.append(
            _check(
                key="vision",
                title="识图",
                status=status,
                configured=enabled,
                actual=actual,
                detail=detail,
                evidence=f"described={stats['described']} / cached={stats['cached']} / failed={stats['failed']} / skipped={stats['skipped']}",
            )
        )
    except Exception as exc:  # noqa: BLE001
        checks.append(
            _check(
                key="vision",
                title="识图",
                status="unknown",
                configured=False,
                actual="检查失败",
                detail=f"{type(exc).__name__}: {exc}",
            )
        )

    try:
        screen = context.screen
        enabled = bool(getattr(screen, "enabled", False))
        watch = getattr(context.settings, "companion_watch_enabled", False)
        enabled = enabled or watch
        last = _last_value(db, """SELECT max(t) FROM (
            SELECT max(at) t FROM screen_observations UNION ALL
            SELECT max(created_at) FROM episodes WHERE source='companion_watch')""")
        observations = getattr(getattr(context, "watch", None), "observations", lambda _: [])(moment) if watch else []
        age = _age_hours(last, moment)
        if not enabled:
            status, actual, detail = "off", "已关闭", "窥屏开关关闭。"
        elif watch and observations:
            status, actual, detail = "ok", "本次陪伴有采样", "采样计数与保存的陪伴印象分别统计。"
        elif not last or (age is not None and age > 24):
            status, actual, detail = (("warn", "等待实时采样", "检查电脑采录授权与连接。") if watch else
                                      ("off", "按需观察", "未开启实时陪伴，收到邀请时才观察。"))
        else:
            status, actual, detail = "ok", "有观察记录", "最近有实际屏幕观察。"
        checks.append(
            _check(
                key="screen",
                title="屏幕观察",
                status=status,
                configured=enabled,
                actual=actual,
                detail=detail,
                evidence=f"lastObservation={last or '—'} / lastLine={bool(getattr(screen, 'last_line', lambda: '')())}",
            )
        )
    except Exception as exc:  # noqa: BLE001
        checks.append(
            _check(
                key="screen",
                title="屏幕观察",
                status="unknown",
                configured=False,
                actual="检查失败",
                detail=f"{type(exc).__name__}: {exc}",
            )
        )

    try:
        media = context.media.status()
        enabled = bool(media.get("enabled"))
        last = _last_value(db, "SELECT MAX(at) FROM media_observations")
        age = _age_hours(last, moment)
        if not enabled:
            status, actual, detail = "off", "已关闭", "媒体音观察关闭。"
        elif not last:
            status, actual, detail = "warn", "无观察记录", "媒体音观察开启，但没有实际观察记录。"
        elif age is not None and age > 24:
            status, actual, detail = "warn", "很久没观察", f"最近一条媒体观察在 {age:.1f} 小时前。"
        else:
            status, actual, detail = "ok", "有观察记录", "最近有实际媒体音观察。"
        checks.append(
            _check(
                key="media",
                title="电脑媒体音",
                status=status,
                configured=enabled,
                actual=actual,
                detail=detail,
                evidence=f"lastObservation={last or '—'} / interval={media.get('intervalMinutes')}min / lastError={media.get('lastError') or '—'}",
            )
        )
    except Exception as exc:  # noqa: BLE001
        checks.append(
            _check(
                key="media",
                title="电脑媒体音",
                status="unknown",
                configured=False,
                actual="检查失败",
                detail=f"{type(exc).__name__}: {exc}",
            )
        )

    try:
        video = context.videos.status()
        available = bool(video.get("available"))
        if not available:
            status, actual, detail = "fail", "不可用", "ffmpeg/视频处理器不可用。"
        elif video.get("lastError"):
            status, actual, detail = "warn", "最近失败", str(video.get("lastError"))[:200]
        elif video.get("succeeded"):
            status, actual, detail = "ok", "有处理记录", f"本次启动后成功解析 {video['succeeded']} 个视频。"
        else:
            status, actual, detail = "ok", "处理器就绪", "本次启动后尚无成功解析记录，未验证外部平台的可访问性。"
        checks.append(
            _check(
                key="video",
                title="视频理解",
                status=status,
                configured=True,
                actual=actual,
                detail=detail,
                evidence=f"ffmpeg={video.get('ffmpeg')}",
            )
        )
    except Exception as exc:  # noqa: BLE001
        checks.append(
            _check(
                key="video",
                title="视频理解",
                status="unknown",
                configured=False,
                actual="检查失败",
                detail=f"{type(exc).__name__}: {exc}",
            )
        )


def _check_companion(context, moment, db, checks, connected):
    # ------------------------------------------------------------ 主动/生活/桌宠
    try:
        proactive = context.proactive.snapshot()
        enabled = bool(proactive.get("enabled"))
        last = _last_value(db, "SELECT MAX(iso) FROM proactive_log WHERE decision='sent'")
        decision = _last_value(db, "SELECT MAX(iso) FROM proactive_log")
        age = _age_hours(last, moment)
        sent_today = _count(
            db,
            "SELECT COUNT(*) FROM proactive_log WHERE decision='sent' AND substr(iso,1,10)=?",
            (moment.date().isoformat(),),
        )
        job = _job(context, "companion_life")
        if not enabled:
            status, actual, detail = "off", "已关闭", "主动消息开关关闭。"
        elif job is None or not job.get("scheduled"):
            status, actual, detail = "fail", "任务未循环", "主动消息开启，但调度器没有循环。"
        elif _count(db, "SELECT COUNT(*) FROM contact_chain"):
            status, actual, detail = "ok", "联系链已建立", f"最近判断 {decision or '暂无'}。普通联系与实时陪伴分开统计。"
            if age is not None and age > 48:
                status, actual = "warn", "近期未单独联系"
                detail += f" 距上次日常主动联系 {age:.1f} 小时，可能是主动留白。"
        elif not last:
            status, actual, detail = "unknown", "等待首轮决定", "任务已注册，尚未观察到实际联系决定。"
        elif age is not None and age > 48:
            status, actual, detail = "warn", "很久没决策", f"最近一条主动决策在 {age:.1f} 小时前。"
        else:
            status, actual, detail = "ok", "有决策记录", "有实际主动消息决策记录。"
        checks.append(
            _check(
                key="proactive",
                title="主动消息",
                status=status,
                configured=enabled,
                actual=actual,
                detail=detail,
                evidence=f"lastLog={last or '—'} / sentToday={sent_today}",
            )
        )
    except Exception as exc:  # noqa: BLE001
        checks.append(
            _check(
                key="proactive",
                title="主动消息",
                status="unknown",
                configured=False,
                actual="检查失败",
                detail=f"{type(exc).__name__}: {exc}",
            )
        )

    try:
        configured_napcat = str(getattr(context.settings, "napcat_path", "") or "")
        path_ok = bool(configured_napcat) and Path(configured_napcat).exists()
        if not path_ok:
            status, actual, detail = "off", "未配置", "没有可用的 NapCat 路径。"
        elif connected:
            status, actual, detail = "ok", "已连接", "OneBot 已连上，NapCat 链路可用。"
        else:
            status, actual, detail = "warn", "进程/登录未确认", "路径存在，但 OneBot 未连接。"
        checks.append(
            _check(
                key="napcat",
                title="NapCat 链路",
                status=status,
                configured=path_ok,
                actual=actual,
                detail=detail,
                evidence=f"path={configured_napcat or '—'}",
                action="" if status == "ok" else "到「QQ 连接」页启动/登录 NapCat。",
            )
        )
    except Exception as exc:  # noqa: BLE001
        checks.append(
            _check(
                key="napcat",
                title="NapCat 链路",
                status="unknown",
                configured=False,
                actual="检查失败",
                detail=f"{type(exc).__name__}: {exc}",
            )
        )


def collect(context: Any, *, now: datetime | None = None) -> dict[str, Any]:
    from app.life.time import local_time

    moment = local_time(now)
    db = context.memory.db
    checks: list[dict[str, Any]] = []

    jobs, connected = _check_connection(context, db, checks)
    _check_model(context, moment, db, checks)
    _check_memory(context, moment, db, checks)
    _check_voice(context, db, checks)
    _check_media(context, moment, db, checks)
    _check_companion(context, moment, db, checks, connected)

    from app.health_runtime import collect_current

    checks.extend(collect_current(context, moment))
    for check in checks:
        key = check["key"]
        check["category"] = ("后台任务" if key.startswith("job.") or key == "scheduler" else
                             "连接与进程" if key in {"onebot", "napcat", "live2d"} else
                             "聊天与交付" if key.startswith("voice.") or key in {"proactive", "companion", "delivery", "delivery.unknown"} else "记忆与生活")

    # ------------------------------------------------------------ 汇总
    summary = {
        "ok": sum(1 for item in checks if item["status"] == "ok"),
        "warn": sum(1 for item in checks if item["status"] == "warn"),
        "fail": sum(1 for item in checks if item["status"] == "fail"),
        "off": sum(1 for item in checks if item["status"] == "off"),
        "unknown": sum(1 for item in checks if item["status"] == "unknown"),
    }
    findings = [
        {
            "key": item["key"],
            "title": item["title"],
            "status": item["status"],
            "actual": item["actual"],
            "detail": item["detail"],
            "action": item["action"],
        }
        for item in checks
        if item["status"] in {"fail", "warn", "unknown"}
    ]
    overall = "critical" if summary["fail"] else ("attention" if summary["warn"] or summary["unknown"] else "ok")
    return {
        "generatedAt": moment.isoformat(timespec="seconds"),
        "overall": overall,
        "summary": summary,
        "checks": checks,
        "findings": findings,
        "jobs": jobs,
        "activeHours": round(monitor.active_hours(db, now=moment), 2),
        "targetHours": monitor.TARGET_HOURS,
    }
