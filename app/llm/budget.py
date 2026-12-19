"""按任务选择思考上限，不改模型、不把回复长度当思考预算。"""
from __future__ import annotations

import re
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

_profile: ContextVar[str] = ContextVar('thinking_profile', default='')
_COMPLEX = re.compile(r'还记得|回忆|以前|那时候|为什么|怎么理解|分析|比较|规划|矛盾|误会|信任|关系|完成.*计划|约定.*完成')


def classify(text: str) -> str:
    return 'complex' if len(text) >= 100 or _COMPLEX.search(text) else 'ordinary'


@contextmanager
def thinking_profile(profile: str):
    token = _profile.set(profile)
    try:
        yield
    finally:
        _profile.reset(token)


def current_profile() -> str:
    return _profile.get()


def budgeted_slot(slot: Any, name: str, settings: Any):
    if _profile.get() == 'short' and name in {'chat', 'summarize'} and slot.model.casefold().startswith('qwen'):
        return slot.model_copy(update={'enable_thinking': False, 'thinking_budget': None, 'reasoning_effort': ''})
    if (name == 'chat' and _profile.get() == 'companion' and getattr(settings, 'companion_enabled', False)
            and getattr(settings, 'companion_quality', 'provider') == 'provider'
            and slot.enable_thinking is not False
            and slot.model.casefold().startswith('qwen')):
        return slot.model_copy(update={'enable_thinking': True, 'thinking_budget': None, 'reasoning_effort': ''})
    if (not getattr(settings, 'adaptive_thinking_enabled', True) or name not in {'chat', 'summarize'}
            or slot.enable_thinking is not True or not slot.model.casefold().startswith('qwen')):
        return slot
    profile = 'background' if name == 'summarize' else _profile.get() or 'ordinary'
    if profile == 'companion':
        profile = 'complex'
    default = {'ordinary': 3072, 'complex': 12288, 'background': 12288}[profile]
    value = int(getattr(settings, f'thinking_{profile}_tokens', default))
    if slot.thinking_budget:
        value = min(value, slot.thinking_budget)
    return slot.model_copy(update={'thinking_budget': value, 'reasoning_effort': ''})


def background_output(settings: Any) -> int:
    return int(getattr(settings, 'background_output_tokens', 8192))


def completion_limit(slot: Any, answer_tokens: int | None = None) -> int:
    """千问的显式总生成限额同时容纳思考与正文，包括调用方覆盖的短输出。

    部分兼容服务把 max_tokens 映射为 max_completion_tokens。只比较两者
    大小仍会挤占正文空间，因此以调用方正文限额加上实际思考预算发送。
    未明确限制输出或未给出思考预算时，保持供应商原有语义。
    """
    limit = slot.max_tokens if answer_tokens is None else answer_tokens
    if (limit and limit > 0 and slot.model.casefold().startswith('qwen')
            and slot.enable_thinking is not False and slot.thinking_budget):
        return limit + slot.thinking_budget
    return limit
