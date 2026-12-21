"""OpenAI 兼容的模型客户端。

只实现这个项目真正用到的两个端点：chat/completions 与 embeddings。
故意不引 openai SDK —— 一个 httpx 客户端就够，少一层抽象，报错也看得清。
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

import httpx

from app.config import LLMSlot
from app.core.logging import get_logger

log = get_logger("llm.client")

# DashScope text-embedding-v4 单次最多 10 条；超过会直接 400。
# 统一在这里切批，调用方可以一次传几十条。
EMBED_BATCH_SIZE = 10
def connection_detail(exc: BaseException) -> str:
    """只记录类型/系统错误码，不把请求正文、鉴权和代理密码写进日志。"""
    pending, seen, parts = [exc], set(), []
    while pending and len(seen) < 16:
        item = pending.pop(0)
        if id(item) in seen:
            continue
        seen.add(id(item))
        code = getattr(item, 'winerror', None) or getattr(item, 'errno', None)
        parts.append(type(item).__name__+(f'(os={code})' if code is not None else ''))
        pending.extend(e for e in (item.__cause__, item.__context__) if e is not None)
        pending.extend(getattr(item, 'exceptions', ()))
    return ' -> '.join(parts)


class LLMError(RuntimeError):
    def __init__(self, message: str, *, status: int | None = None, body: str = "") -> None:
        super().__init__(message)
        self.status = status
        self.body = body

    def diagnostic(self) -> str:
        """只提取状态、错误码和预算数值，不把服务回显的正文/密钥写入日志。"""
        parts = [str(self)]
        try:
            error = json.loads(self.body).get('error', {})
            if isinstance(error, dict):
                code = str(error.get('code') or '')
                if re.fullmatch(r'[A-Za-z0-9_.-]{1,80}', code):
                    parts.append(code)
                message = str(error.get('message') or '')
                for key, value in re.findall(r'\b(max_completion_tokens|thinking_budget)\s*\[(\d{1,9})\]', message):
                    parts.append(f'{key}={value}')
        except (TypeError, ValueError, AttributeError):
            pass
        return ' / '.join(parts)


@dataclass
class ChatResult:
    text: str
    model: str = ""
    prompt_tokens: int = 0
    completion_tokens: int = 0
    latency_ms: int = 0
    finish_reason: str = ""
    # 推理型模型的思考草稿（reasoning_content）。**不是正文**，交给
    # app/llm/recover.py 决定怎么用：先试着从里面抠 JSON，抠不到才走短重试。
    reasoning: str = ""
    raw: dict[str, Any] = field(default_factory=dict)
    reasoning_tokens: int | None = None
    cached_prompt_tokens: int | None = None
    request_parameters: dict[str, Any] = field(default_factory=dict)
    attempts: int = 1
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    dropped_parameters: list[str] = field(default_factory=list)

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens


class LLMClient:
    def __init__(self, *, timeout: float = 120.0, connect_timeout: float = 15.0) -> None:
        self._client = httpx.AsyncClient(
            trust_env=False,
            timeout=httpx.Timeout(timeout, connect=connect_timeout),
            limits=httpx.Limits(max_connections=16, max_keepalive_connections=8),
        )
        self._closed = False

    async def close(self) -> None:
        self._closed = True
        await self._client.aclose()

    async def _post(self, url: str, **kwargs: Any) -> httpx.Response:
        if self._closed:
            raise RuntimeError('模型客户端已关闭')
        try:
            return await self._client.post(url, **kwargs)
        except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
            log.warning('模型连接失败 host=%s route=direct cause=%s', urlsplit(url).hostname or '', connection_detail(exc))
            raise

    # ------------------------------------------------------------------- chat
    async def chat(
        self,
        slot: LLMSlot,
        messages: list[dict[str, Any]],
        *,
        json_mode: bool = False,
        temperature: float | None = None,
        max_tokens: int | None = None,
        tools: list[dict[str, Any]] | None = None,
        tool_choice: str | None = None,
        retries: int = 2,
        timeout: float | None = None,
    ) -> ChatResult:
        """调用 chat/completions。

        `timeout` 是**整次调用（含全部重试）**的总预算，不是单次读超时：
        httpx 的分项超时挡不住「每秒钟吐一个字节」的慢速响应，而上游一旦挂住，
        调度器的定时任务就会一直停在 `running`，主动消息从此静默停摆。
        识图场景直接传 `timeout=60, retries=0`，预算耗尽后明确标记未取得画面依据。
        """
        if timeout is None:
            return await self._chat_with_retries(
                slot,
                messages,
                json_mode=json_mode,
                tools=tools, tool_choice=tool_choice,
                temperature=temperature,
                max_tokens=max_tokens,
                retries=retries,
            )
        try:
            async with asyncio.timeout(timeout):
                return await self._chat_with_retries(
                    slot,
                    messages,
                    json_mode=json_mode,
                    tools=tools, tool_choice=tool_choice,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    retries=retries,
                    request_timeout=timeout,
                )
        except TimeoutError as exc:
            raise LLMError(f"调用 {slot.model} 超时（总预算 {timeout:.0f}s）") from exc

    async def _chat_with_retries(
        self,
        slot: LLMSlot,
        messages: list[dict[str, Any]],
        *,
        json_mode: bool = False,
        temperature: float | None = None,
        max_tokens: int | None = None,
        tools: list[dict[str, Any]] | None = None,
        tool_choice: str | None = None,
        retries: int = 2,
        request_timeout: float | None = None,
    ) -> ChatResult:
        payload: dict[str, Any] = {
            "model": slot.model,
            "messages": messages,
            "temperature": slot.temperature if temperature is None else temperature,
            "stream": False,
        }
        from app.llm.budget import completion_limit

        limit = completion_limit(slot, max_tokens)
        if limit and limit > 0:
            payload["max_tokens"] = limit
        if tools is not None:
            payload["tools"] = tools
            payload["tool_choice"] = tool_choice or "auto"
        if json_mode and not tools:
            payload["response_format"] = {"type": "json_object"}
        if slot.enable_thinking is not None or slot.thinking_budget is not None:
            deepseek = slot.model.casefold().startswith("deepseek-v4.1-flash") and slot.thinking_budget is None
            if not (slot.model.casefold().startswith("qwen") or deepseek):
                raise LLMError("独立思考模式和预算目前适配百炼千问；此模型请保持供应商默认")
            if slot.enable_thinking is not None:
                payload["enable_thinking"] = slot.enable_thinking
            if slot.thinking_budget is not None and slot.enable_thinking is not False:
                payload["thinking_budget"] = slot.thinking_budget
        if slot.reasoning_effort and "thinking_budget" not in payload and slot.enable_thinking is not False:
            payload["reasoning_effort"] = slot.reasoning_effort

        headers = {
            "Authorization": f"Bearer {slot.api_key}",
            "Content-Type": "application/json",
        }

        last_error: Exception | None = None
        # 有些 OpenAI 兼容端点（尤其带 exp / preview 字样的模型）不认 response_format，
        # 会直接 400。那不是「模型不能用」，只是参数不认——而我们本来就在提示词里
        # 写明「只输出一个 JSON 对象」，少了这个参数顶多格式没那么稳，
        # 总好过整条识图链路直接不可用。所以第一次被拒后摘掉它重试。
        dropped_json_mode = False
        dropped_reasoning = False
        attempt = 0
        requests = 0
        while attempt <= retries:
            requests += 1
            started = time.perf_counter()
            try:
                response = await self._post(
                    slot.chat_completions_url, json=payload, headers=headers,
                    **({'timeout': httpx.Timeout(request_timeout, connect=min(15.0, request_timeout))}
                       if request_timeout is not None else {}),
                )
            except httpx.HTTPError as exc:
                last_error = exc
                log.warning("请求 %s 失败 (%s/%s): %s [%s]", slot.model, attempt + 1, retries + 1, exc, connection_detail(exc))
                # 最后一轮失败后不要再等：调用方已经在等结果了，白睡几秒没有意义
                if attempt < retries:
                    await self._backoff(attempt)
                attempt += 1
                continue

            latency_ms = int((time.perf_counter() - started) * 1000)

            if response.status_code >= 400:
                body = response.text[:600]
                if (
                    "response_format" in payload
                    and response.status_code == 400
                    and "response_format" in body
                ):
                    dropped_json_mode = True
                    payload.pop("response_format", None)
                    log.info("%s 不认 response_format，摘掉这个参数重试", slot.model)
                    continue
                if (
                    response.status_code == 400
                    and "reasoning_effort" in payload
                    and "reasoning_effort" in body
                ):
                    dropped_reasoning = True
                    payload.pop("reasoning_effort", None)
                    log.info("%s 不认 reasoning_effort，摘掉这个参数重试", slot.model)
                    continue
                # 4xx 多数是配置问题，重试无意义（429 除外）
                if response.status_code != 429 and response.status_code < 500:
                    raise LLMError(
                        f"{slot.model} 返回 {response.status_code}",
                        status=response.status_code,
                        body=body,
                    )
                last_error = LLMError(
                    f"{slot.model} 返回 {response.status_code}", status=response.status_code, body=body
                )
                log.warning("上游 %s (%s/%s): %s", response.status_code, attempt + 1, retries + 1, body[:200])
                if attempt < retries:
                    await self._backoff(attempt)
                attempt += 1
                continue

            try:
                data = response.json()
            except ValueError as exc:
                raise LLMError(f"{slot.model} 返回了非 JSON 响应", body=response.text[:400]) from exc

            result = self._parse_chat(data, latency_ms, slot)
            result.attempts = requests
            result.request_parameters = {key: payload[key] for key in (
                "max_tokens", "reasoning_effort", "enable_thinking", "thinking_budget",
            ) if key in payload}
            result.dropped_parameters = (["response_format"] if dropped_json_mode else []) + (
                ["reasoning_effort"] if dropped_reasoning else []
            )
            return result

        raise LLMError(f"调用 {slot.model} 失败: {last_error}") from last_error

    @staticmethod
    def _parse_chat(data: dict[str, Any], latency_ms: int, slot: LLMSlot) -> ChatResult:
        choices = data.get("choices") or []
        if not choices:
            raise LLMError(f"{slot.model} 响应里没有 choices", body=str(data)[:400])

        choice = choices[0]
        message = choice.get("message") or {}
        content = message.get("content")

        # 有些实现会把内容放成数组形式
        if isinstance(content, list):
            content = "".join(
                part.get("text", "") for part in content if isinstance(part, dict)
            )

        # 推理型模型会「只想不答」：content 是**空字符串**（不是 None），
        # 真正的输出全在 reasoning_content 里。
        #
        # 这里只把草稿带出去，**绝不塞进 text**：草稿是散文式推理，
        # 一旦当正文，下游的纯文本兜底就会把她的「心里话」当消息发出去——
        # 那比空回复更糟。怎么用草稿由 app/llm/recover.py 决定（先抠 JSON，抠不到才重试）。
        reasoning = str(message.get("reasoning_content") or "")
        if content is None:
            content = ""

        usage = data.get("usage") or {}
        def detail_tokens(group: str, key: str) -> int | None:
            value = (usage.get(group) or {}).get(key)
            try:
                return max(0, int(value)) if value is not None else None
            except (TypeError, ValueError):
                return None
        return ChatResult(
            text=str(content),
            tool_calls=message.get("tool_calls") or [],
            model=str(data.get("model") or slot.model),
            prompt_tokens=int(usage.get("prompt_tokens") or 0),
            completion_tokens=int(usage.get("completion_tokens") or 0),
            latency_ms=latency_ms,
            finish_reason=str(choice.get("finish_reason") or ""),
            reasoning=reasoning,
            raw=data,
            reasoning_tokens=detail_tokens("completion_tokens_details", "reasoning_tokens"),
            cached_prompt_tokens=detail_tokens("prompt_tokens_details", "cached_tokens"),
        )

    # -------------------------------------------------------------- embeddings
    async def embed(self, slot: LLMSlot, texts: list[str], *, retries: int = 2) -> list[list[float]]:
        if not texts:
            return []
        # 一些兼容端点（DashScope text-embedding-v4）限制单批 ≤10 条。
        # 这里统一切批，避免整批 400 导致记忆全部没有向量。
        vectors: list[list[float]] = []
        for start in range(0, len(texts), EMBED_BATCH_SIZE):
            chunk = [str(text or " ")[:8000] for text in texts[start : start + EMBED_BATCH_SIZE]]
            vectors.extend(await self._embed_batch(slot, chunk, retries=retries))
        return vectors

    async def _embed_batch(
        self, slot: LLMSlot, texts: list[str], *, retries: int = 2
    ) -> list[list[float]]:
        payload = {"model": slot.model, "input": texts, "encoding_format": "float"}
        headers = {
            "Authorization": f"Bearer {slot.api_key}",
            "Content-Type": "application/json",
        }

        last_error: Exception | None = None
        for attempt in range(retries + 1):
            try:
                response = await self._post(slot.embeddings_url, json=payload, headers=headers)
            except httpx.HTTPError as exc:
                last_error = exc
                if attempt < retries:
                    await self._backoff(attempt)
                continue

            if response.status_code >= 400:
                body = response.text[:400]
                if response.status_code != 429 and response.status_code < 500:
                    raise LLMError(
                        f"embedding 返回 {response.status_code}", status=response.status_code, body=body
                    )
                last_error = LLMError(f"embedding 返回 {response.status_code}", body=body)
                if attempt < retries:
                    await self._backoff(attempt)
                continue

            data = response.json()
            rows = data.get("data") or []
            rows.sort(key=lambda row: row.get("index", 0))
            return [list(map(float, row.get("embedding") or [])) for row in rows]

        raise LLMError(f"embedding 调用失败: {last_error}") from last_error

    # ----------------------------------------------------------------- helpers
    @staticmethod
    async def _backoff(attempt: int) -> None:
        await asyncio.sleep(min(8.0, 1.5 * (2**attempt)))
