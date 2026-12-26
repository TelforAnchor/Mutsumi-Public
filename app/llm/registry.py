"""模型槽位注册表 + 用量计量。

四个槽位（chat / vision / summarize / embedding）在这里统一取用，
顺带记录 token 与延迟——后台的"花了多少钱"就靠这。
"""

from __future__ import annotations

import json
import threading
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from app.config import LLMSlot, LLMSlotName, Settings
from app.core.logging import get_logger
from app.llm.client import ChatResult, LLMClient

log = get_logger("llm.registry")

SLOT_NAMES: tuple[LLMSlotName, ...] = ("chat", "vision", "summarize", "embedding")


def _host(url: str) -> str:
    """取 base_url 的主机名，用来判断两个槽位是不是同一家供应商。"""
    try:
        return (urlsplit(url.strip()).hostname or "").lower()
    except ValueError:
        return ""


@dataclass
class UsageMeter:
    """按天累计的用量。跨重启保留，避免"重启一次就忘了花了多少"。"""

    path: Path
    day: str = ""
    calls: dict[str, int] = field(default_factory=dict)
    prompt_tokens: int = 0
    completion_tokens: int = 0
    errors: int = 0
    total_latency_ms: int = 0
    details: dict[str, dict[str, Any]] = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def __post_init__(self) -> None:
        self._load()

    def _load(self) -> None:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.day = date.today().isoformat()
            return
        if data.get("day") == date.today().isoformat():
            self.day = data["day"]
            self.calls = dict(data.get("calls") or {})
            self.prompt_tokens = int(data.get("promptTokens") or 0)
            self.completion_tokens = int(data.get("completionTokens") or 0)
            self.errors = int(data.get("errors") or 0)
            self.total_latency_ms = int(data.get("totalLatencyMs") or 0)
            self.details = dict(data.get("detailsByModel") or {})
        else:
            self.day = date.today().isoformat()

    def _rollover(self) -> None:
        today = date.today().isoformat()
        if self.day != today:
            self.day = today
            self.calls.clear()
            self.details.clear()
            self.prompt_tokens = self.completion_tokens = self.errors = self.total_latency_ms = 0

    def _save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(
                json.dumps(
                    {
                        "day": self.day,
                        "calls": self.calls,
                        "promptTokens": self.prompt_tokens,
                        "completionTokens": self.completion_tokens,
                        "errors": self.errors,
                        "totalLatencyMs": self.total_latency_ms,
                        "detailsByModel": self.details,
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
        except OSError:
            log.debug("用量持久化失败", exc_info=True)

    def record(
        self,
        slot: str,
        *,
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
        latency_ms: int = 0,
        ok: bool = True,
        result: ChatResult | None = None,
    ) -> None:
        with self._lock:
            self._rollover()
            self.calls[slot] = self.calls.get(slot, 0) + 1
            self.prompt_tokens += prompt_tokens
            self.completion_tokens += completion_tokens
            self.total_latency_ms += latency_ms
            if not ok:
                self.errors += 1
            if result is not None:
                key = f"{slot}|{result.model}"
                detail = self.details.setdefault(key, {
                    "slot": slot, "model": result.model, "calls": 0,
                    "promptTokens": 0, "completionTokens": 0, "reasoningTokens": 0,
                    "cachedPromptTokens": 0, "reasoningReportedCalls": 0, "cachedReportedCalls": 0,
                })
                detail["calls"] += 1
                detail["promptTokens"] += result.prompt_tokens
                detail["completionTokens"] += result.completion_tokens
                for attr, total, reported in (("reasoning_tokens", "reasoningTokens", "reasoningReportedCalls"),
                                               ("cached_prompt_tokens", "cachedPromptTokens", "cachedReportedCalls")):
                    value = getattr(result, attr, None)
                    if value is not None:
                        detail[total] += value
                        detail[reported] += 1
                detail.update(lastParameters=result.request_parameters, lastAttempts=result.attempts,
                              droppedParameters=result.dropped_parameters, lastFinishReason=result.finish_reason)
            self._save()

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            self._rollover()
            calls = sum(self.calls.values())
            return {
                "day": self.day,
                "calls": calls,
                "callsBySlot": dict(self.calls),
                "promptTokens": self.prompt_tokens,
                "completionTokens": self.completion_tokens,
                "totalTokens": self.prompt_tokens + self.completion_tokens,
                "errors": self.errors,
                "avgLatencyMs": int(self.total_latency_ms / calls) if calls else 0,
                "detailsByModel": {key: dict(value) for key, value in self.details.items()},
            }


class ModelRegistry:
    supports_tool_calls = True

    def __init__(self, settings: Settings, client: LLMClient) -> None:
        self.settings = settings
        self.client = client
        self.usage = UsageMeter(settings.data_dir / "usage.json")
        # 继承 Key 这件事每个进程只该播报一次：`slot("vision")` 会被
        # `is_available()`、后台状态轮询、每次识图反复调用，逐次打 INFO
        # 会把控制台刷满，让人以为出了什么反复重试的问题。
        self._vision_inherit_logged = False

    # ------------------------------------------------------------------ slots
    def slot(self, name: LLMSlotName) -> LLMSlot:
        """取一个槽位的实际配置。

        **vision 槽位允许继承 chat 的 Key**：百炼这类平台的 Key 是账号级的，
        同一个 Key 能调所有模型；而识图是可选功能，用户很容易只配了聊天、
        以为识图会自动用同一把 Key。结果图片永远被当成「（发来一张图片）」，
        界面上却看不出哪里没配。

        只在**同一家供应商**（base_url 主机相同）且 vision 自己没填 Key 时才继承，
        免得把 A 家的 Key 发到 B 家去。
        """
        slot = self.settings.llm_slot(name)
        if name != "vision" or slot.api_key:
            return slot

        chat = self.settings.llm_slot("chat")
        if not chat.api_key or _host(chat.base_url) != _host(slot.base_url):
            return slot
        if not self._vision_inherit_logged:
            self._vision_inherit_logged = True
            log.info("vision 槽位没填 Key，沿用 chat 槽位的 Key（同一供应商，只提示这一次）")
        return slot.model_copy(update={"api_key": chat.api_key})

    def is_available(self, name: LLMSlotName) -> bool:
        return self.slot(name).configured

    def describe(self) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        for name in SLOT_NAMES:
            slot = self.slot(name)
            out[name] = {
                "baseUrl": slot.base_url,
                "model": slot.model,
                "temperature": slot.temperature,
                "maxTokens": slot.max_tokens,
                "configured": slot.configured,
                "apiKeyMasked": _mask(slot.api_key),
                "thinkingMode": "供应商默认" if slot.enable_thinking is None else ("开启" if slot.enable_thinking else "关闭"),
                "thinkingBudget": slot.thinking_budget,
            }
        return out

    # ------------------------------------------------------------------- chat
    async def review_summary(self, messages, model: str) -> ChatResult:
        expert = model == self.settings.summary_review_expert.strip()
        limit = self.settings.summary_review_expert_tokens if expert else self.settings.summary_review_max_tokens
        return await self._request("chat", messages, json_mode=True, temperature=0.0, max_tokens=limit,
                                   timeout=self.settings.summary_review_timeout, retries=0, review_model=model)

    async def chat_director(self, messages, *, escalate=False) -> ChatResult:
        from app.llm.budget import thinking_profile

        with thinking_profile("complex" if escalate else "short"):
            return await self._request("chat", messages, json_mode=True, temperature=0.1, retries=0,
                                   director_stage="review" if escalate else "director")

    async def chat(self, name: LLMSlotName, messages: list[dict[str, Any]], **kwargs) -> ChatResult:
        return await self._request(name, messages, **kwargs)

    async def _request(
        self,
        name: LLMSlotName,
        messages: list[dict[str, Any]],
        *,
        json_mode: bool = False,
        temperature: float | None = None,
        max_tokens: int | None = None,
        timeout: float | None = None,
        tools: list[dict[str, Any]] | None = None,
        tool_choice: str | None = None,
        retries: int = 2,
        director_stage: str = "",
        review_model: str = "",
    ) -> ChatResult:
        slot = self.slot(name)
        from app.llm.budget import budgeted_slot

        if review_model:
            expert = review_model == self.settings.summary_review_expert.strip()
            director_stage = "summary_expert" if expert else "summary_review"
            thinking = {"on": True, "off": False}.get(self.settings.summary_review_thinking)
            slot = slot.model_copy(update={"model": review_model, "reasoning_effort": "",
                                           "thinking_budget": None, "enable_thinking": thinking})
        elif director_stage:
            model = (self.settings.llm_director_escalation_model if director_stage == "review"
                     else self.settings.llm_director_model)
            slot = slot.model_copy(update={"model": model.strip() or slot.model})
        elif name == "chat" and (
            getattr(self.settings, "companion_watch_enabled", False)
            or getattr(self.settings, "resource_game_mode", False)
        ):
            companion_model = str(getattr(self.settings, "llm_companion_chat_model", "") or "").strip()
            if companion_model:
                slot = slot.model_copy(update={"model": companion_model})
        if not review_model:
            model_name = slot.model.casefold()
            if not model_name.startswith("qwen"):
                # OpenAI 兼容服务不一定接受百炼千问的思考参数：
                # deepseek-v4.1-flash 仅支持 enable_thinking（不支持 thinking_budget / reasoning_effort），
                # 其余非千问模型（如 glm-5.3）沿用服务端默认，避免切换模型时报错。
                if model_name.startswith("deepseek-v4.1-flash"):
                    thinking_override = (
                        (director_stage == "review")
                        if director_stage
                        else slot.enable_thinking
                    )
                    slot = slot.model_copy(update={
                        "enable_thinking": thinking_override,
                        "thinking_budget": None,
                        "reasoning_effort": "",
                    })
                else:
                    slot = slot.model_copy(update={
                        "enable_thinking": None,
                        "thinking_budget": None,
                        "reasoning_effort": "",
                    })
            slot = budgeted_slot(slot, name, self.settings)
        if not slot.configured:
            raise RuntimeError(f"模型槽位 {name} 未配置（缺少 api_key / model）")
        # 后台长思考允许较慢，但整次调用含重试须有硬上限。
        # 调用方明确给出的更短/更长总时限仍优先。
        if name == 'summarize' and timeout is None:
            timeout = 300.0
        try:
            result = await self.client.chat(
                slot,
                messages,
                **({"tools": tools, "tool_choice": tool_choice} if tools is not None else {}),
                json_mode=json_mode,
                temperature=temperature,
                max_tokens=max_tokens,
                retries=retries,
                timeout=timeout,
            )
        except Exception:
            self.usage.record(director_stage or name, ok=False)
            raise
        self.usage.record(
            director_stage or name,
            prompt_tokens=result.prompt_tokens,
            completion_tokens=result.completion_tokens,
            latency_ms=result.latency_ms,
            result=result,
        )
        return result

    # -------------------------------------------------------------- embedding
    async def embed(self, texts: list[str]) -> list[list[float]]:
        slot = self.slot("embedding")
        if not slot.configured:
            raise RuntimeError("embedding 槽位未配置")
        vectors = await self.client.embed(slot, texts)
        self.usage.record("embedding")
        return vectors


def _mask(secret: str) -> str:
    if not secret:
        return ""
    if len(secret) <= 8:
        return "*" * len(secret)
    return f"{secret[:4]}{'*' * 6}{secret[-4:]}"
