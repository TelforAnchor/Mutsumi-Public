"""被动记录对话出口的因果链；无模型调用、数据库写入或常驻任务。"""
from __future__ import annotations

import json
import logging
import re
import threading
import time
import uuid
from datetime import datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

from app.core.logging import get_logger

log = get_logger("reply.diagnostics")
_SECRET = re.compile(r"\bsk-[A-Za-z0-9_-]{8,}|(?i:Bearer)\s+[A-Za-z0-9._~-]+")
_VISIBLE_META = re.compile(r"(?:^|\n)\s*(?:affection_signal|memory_note|inner_thought|emotion|情绪)\s*[:：]", re.I)


def turn_metrics() -> dict[str, int]:
    return dict.fromkeys((
        "perceive_ms", "recall_ms", "habit_ms", "generate_ms", "tool_ms",
        "retry_ms", "tts_ms", "deliver_ms", "total_end_to_end_ms", "llm_calls",
        "director_ms", "director_escalated", "actor_ms",
    ), 0)


def elapsed_ms(start: float) -> int:
    return round((time.perf_counter() - start) * 1000)


def excerpt(value: Any, limit: int = 8192) -> dict[str, Any]:
    text = str(value or "")
    return {"text": _SECRET.sub("[redacted]", text[:limit]), "chars": len(text), "truncated": len(text) > limit}


def reply_shape(reply: Any, *, detail: bool = False) -> dict[str, Any]:
    bubbles = list(getattr(reply, "bubbles", ()) or ())
    result = {
        "parse_ok": reply.parse_ok, "pass": reply.is_pass,
        "warnings": list(reply.warnings), "text_chars": len(reply.text),
        "action_chars": len(reply.action), "bubble_chars": [len(b) for b in bubbles],
    }
    if detail:
        result.update(text=excerpt(reply.text), action=excerpt(reply.action, 1000),
                      bubbles=[excerpt(b, 2000) for b in bubbles[:10]])
    return result


class ReplyTrace:
    def __init__(self, identity: dict[str, Any]) -> None:
        self.identity = identity
        self.id = uuid.uuid4().hex[:16]
        self.started = time.perf_counter()
        self.stage = "received"
        self.failure = ""
        self.events: list[dict[str, Any]] = []
        self.responses: list[dict[str, Any]] = []
        self.candidates: list[dict[str, Any]] = []
        self.recent: list[dict[str, Any]] = []
        self.anomalies: list[str] = []

    def elapsed(self) -> int:
        return int((time.perf_counter() - self.started) * 1000)

    def event(self, stage: str, **fields: Any) -> None:
        self.stage = stage
        if len(self.events) < 64:
            self.events.append({"stage": stage, "elapsed_ms": self.elapsed(), **fields})

    def fail(self, code: str, **fields: Any) -> None:
        self.failure = code
        self.event("terminal_failure", code=code, **fields)

    def response(self, stage: str, result: Any) -> None:
        self.event(stage, finish_reason=getattr(result, "finish_reason", ""),
                   model=result.model, content_chars=len(result.text or ""),
                   reasoning_chars=len(getattr(result, "reasoning", "") or ""),
                   prompt_tokens=result.prompt_tokens, completion_tokens=result.completion_tokens,
                   latency_ms=getattr(result, "latency_ms", None),
                   parameters=getattr(result, "request_parameters", {}),
                   dropped=getattr(result, "dropped_parameters", []),
                   attempts=getattr(result, "attempts", None))
        if len(self.responses) < 4:
            # 不保存推理草稿；只暂存正文，正常成功时不落盘。
            self.responses.append({"stage": stage, "content": excerpt(result.text)})

    def parsed(self, stage: str, reply: Any) -> None:
        self.event(stage, **reply_shape(reply))
        visible = "\n".join([reply.text, reply.action, *reply.bubbles])
        if "protocol_fields_removed" in reply.warnings and "visible_metadata_removed" not in self.anomalies:
            self.anomalies.append("visible_metadata_removed")
        if _VISIBLE_META.search(visible) and "visible_metadata" not in self.anomalies:
            self.anomalies.append("visible_metadata")
        if len(self.candidates) < 8:
            self.candidates.append({"stage": stage, **reply_shape(reply, detail=True)})


class ReplyDiagnostics:
    """独立文件句柄，不受根日志级别影响；最多约20MiB，写入失败不影响聊天。"""
    def __init__(self, settings: Any) -> None:
        self.settings = settings
        self.path = Path(settings.data_dir) / "logs" / "reply-diagnostics.jsonl"
        self._handler: RotatingFileHandler | None = None
        self._lock = threading.Lock()
        self._write_error = ""
        self.last_id = ""
        self.last_failure = ""

    @property
    def enabled(self) -> bool:
        return bool(getattr(self.settings, "reply_diagnostics_enabled", True))

    def _write(self, record: dict[str, Any]) -> None:
        try:
            payload = json.dumps({"schema": 1, "at": datetime.now().astimezone().isoformat(timespec="milliseconds"),
                                  **record}, ensure_ascii=False)
            with self._lock:
                if self._handler is None:
                    self.path.parent.mkdir(parents=True, exist_ok=True)
                    self._handler = RotatingFileHandler(self.path, maxBytes=4 * 1024 * 1024,
                                                       backupCount=4, encoding="utf-8")
                    self._handler.setFormatter(logging.Formatter("%(message)s"))
                # 直接写入，以便轮转/磁盘错误可被外层捕获，不递归写根日志。
                record_obj = logging.LogRecord("reply-diagnostics", logging.INFO, "", 0, payload, (), None)
                if self._handler.shouldRollover(record_obj):
                    self._handler.doRollover()
                stream = self._handler.stream
                if stream is not None:
                    stream.write(payload + "\n")
                    stream.flush()
            self._write_error = ""
        except Exception as exc:  # noqa: BLE001 - 检测器不能影响被测链路
            error = type(exc).__name__
            if error != self._write_error:
                log.warning("对话诊断未能写入: %s", error)
            self._write_error = error

    def start(self, **identity: Any) -> ReplyTrace | None:
        if not self.enabled:
            return None
        trace = ReplyTrace(identity)
        self._write({"event": "start", "trace_id": trace.id, **identity})
        return trace

    def finish(self, trace: ReplyTrace | None, *, outcome: str, **summary: Any) -> None:
        if trace is None:
            return
        # 网页关闭后不再写正文；已开始的轮次仍保留一条结束摘要。
        detailed = self.enabled and (bool(trace.failure) or bool(trace.anomalies)
                                     or outcome in {"failed", "interrupted"})
        record = {"event": "finish", "trace_id": trace.id, **trace.identity,
                  "outcome": outcome, "failure_code": trace.failure,
                  "anomalies": trace.anomalies, "elapsed_ms": trace.elapsed(), "events": trace.events, **summary}
        if detailed:
            record.update(responses=trace.responses, candidates=trace.candidates, recent_assistant=trace.recent)
        self._write(record)
        self.last_id = trace.id
        if trace.failure:
            self.last_failure = trace.failure

    def snapshot(self) -> dict[str, Any]:
        return {"enabled": self.enabled, "version": 1, "path": str(self.path),
                "lastTraceId": self.last_id, "lastFailure": self.last_failure, "writeError": self._write_error}

    def close(self) -> None:
        with self._lock:
            if self._handler is not None:
                self._handler.close()
                self._handler = None
