"""低预算的运行时行为策略。

参考文档负责“她为什么这样”，这里把其中可执行的部分变成短策略；
不调用模型，不让 LLM 临场推导性格。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.config import reply_bubble_limit
from app.persona.loader import PersonaBundle, PersonaLoader, build_system_prompt

_HERE = Path(__file__).with_name("style_cards.json")


@dataclass
class ResponsePolicy:
    length: str = "minimal"  # minimal / normal
    max_bubbles: int = 2
    question: str = "none"  # none / allowed
    care: str = "concrete"  # concrete / quiet / practical
    initiative: str = "low"  # low / normal / high
    directness: str = "low"
    self_disclosure: str = "low"
    silence_allowed: bool = False
    scene: str = "default"
    reason: str = ""
    card: dict[str, Any] = field(default_factory=dict)


def _text(message: Any) -> str:
    return str(getattr(message, "text", "") or "")


def _state_value(state: Any, key: str, default: Any = "") -> Any:
    return getattr(state, key, default) if state is not None else default


def build_policy(
    message: Any,
    *,
    state: Any = None,
    relationship_stage: str = "",
    settings: Any = None,
) -> ResponsePolicy:
    """用纯代码决定这一轮的表达范围。失败时退回保守默认值。"""
    body = _text(message)
    mood = float(_state_value(state, "mood", 0.0) or 0.0)
    stage = str(relationship_stage or _state_value(state, "relationship_stage", "") or "")
    tired = any(word in body for word in ("累", "困", "熬夜", "加班", "没睡", "疲惫", "难受"))
    conflict = any(word in body for word in ("吵架", "生气", "误会", "不理", "讨厌", "滚"))
    praise = any(word in body for word in ("喜欢你", "可爱", "厉害", "夸", "真好", "重要"))
    intimate = any(word in body for word in ("抱", "亲", "牵手", "想你", "陪我"))
    question = "?" in body or "？" in body or any(word in body for word in ("为什么", "怎么", "然后呢"))

    if tired or praise or conflict or intimate:
        length = "normal"
        scene = (
            "care_tired" if tired else "praise" if praise else "conflict" if conflict else "intimacy"
        )
    else:
        length = "minimal"
        scene = "default"

    question_policy = "allowed" if question and mood > -45 and not conflict else "none"
    care = "concrete" if tired else "quiet" if mood < -30 else "practical"
    if "亲近" in stage or "依赖" in stage or "亲密" in stage:
        initiative = "normal"
    elif "疏远" in stage or "陌生" in stage:
        initiative = "low"
    else:
        initiative = "normal" if stage else "low"
    if conflict:
        directness = "normal"
    elif intimate:
        directness = "low"
    else:
        directness = "normal" if stage else "low"

    return ResponsePolicy(
        length=length,
        max_bubbles=reply_bubble_limit(settings),
        question=question_policy,
        care=care,
        initiative=initiative,
        directness=directness,
        self_disclosure="normal" if (intimate and mood > -20) else "low",
        silence_allowed=bool(mood <= -60 and not question),
        scene=scene,
        reason=f"mood={mood:.0f} stage={stage or '未定'} scene={scene}",
    )


def _load_cards(path: Path = _HERE) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def select_card(policy: ResponsePolicy, *, path: Path = _HERE) -> dict[str, Any]:
    cards = _load_cards(path)
    card = cards.get(policy.scene) or cards.get("default") or {}
    return dict(card) if isinstance(card, dict) else {}


def build_compiled_prompt(
    *,
    dynamic: str,
    policy: ResponsePolicy,
    extra_rules: str = "",
    core_path: Path | None = None,
    persona: PersonaBundle | None = None,
) -> str:
    """编译版 system prompt：核心 + 动态状态 + 短策略 + 一张风格卡。"""
    core_file = core_path or Path(__file__).with_name("core_compiled.md")
    try:
        core = core_file.read_text(encoding="utf-8").strip()
    except OSError:
        core = ""
    if persona is None:
        persona = PersonaLoader(_HERE.parent).load()

    card = select_card(policy)
    lines = [
        core,
        "# ===== 【本轮行为】 =====",
        f"- 气泡上限：{policy.max_bubbles}。依眼前情境选择句数，不凑气泡。",
    ]
    if policy.silence_allowed:
        lines.append("- 如果继续说话只会更糟，可以安静；但不要用沉默惩罚对方。")
    if card:
        lines.append("")
        lines.append("# ===== 【语感卡】 =====")
        for item in card.get("principles", [])[:4]:
            lines.append(f"- {item}")
        if card.get("positive"):
            lines.append("- 正例：" + " / ".join(str(x) for x in card["positive"][:3]))
        if card.get("negative"):
            lines.append("- 反例（不要这样写）：" + " / ".join(str(x) for x in card["negative"][:2]))
    lines.append(extra_rules)
    return build_system_prompt(persona, dynamic=dynamic, extra_rules="\n".join(lines).strip())
