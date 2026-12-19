"""人设文件的加载与拼装。

人设是 markdown 文件，不是代码：

    mutsumi.md   角色卡（最高优先级）
    canon.md     世界观
    style.md     语言风格
    motif.md     意象与生活素材
    boundary.md  亲密互动边界

好处是后台 GUI 直接改文件即可热重载——不重启进程、不改代码。
拼装顺序固定：先铁律，再世界，再风格，最后边界。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from app.core.logging import get_logger

log = get_logger("persona")

# 顺序即优先级：越靠前越"不可违背"
LAYER_ORDER: tuple[tuple[str, str], ...] = (
    ("mutsumi", "角色卡"),
    ("canon", "世界观"),
    ("style", "语言风格"),
    ("motif", "意象与生活素材"),
    ("boundary", "亲密互动边界"),
)

SECTION_TEMPLATE = "\n\n# ===== 【{title}】 =====\n\n{body}\n"


@dataclass
class PersonaBundle:
    """一份已渲染的人设。"""

    text: str
    parts: dict[str, str] = field(default_factory=dict)
    revision: str = ""

    @property
    def char_count(self) -> int:
        return len(self.text)


class PersonaLoader:
    """按文件 mtime 缓存的人设加载器。"""

    def __init__(self, directory: Path, *, order: tuple[tuple[str, str], ...] = LAYER_ORDER) -> None:
        self.directory = directory
        self.order = order
        self._cache: PersonaBundle | None = None
        self._mtimes: dict[str, float] = {}

    # ------------------------------------------------------------------ paths
    def path_for(self, slug: str) -> Path:
        return self.directory / f"{slug}.md"

    def available(self) -> list[str]:
        return [slug for slug, _ in self.order if self.path_for(slug).exists()]

    # ------------------------------------------------------------------- load
    def _fingerprint(self) -> dict[str, float]:
        out: dict[str, float] = {}
        for slug, _ in self.order:
            path = self.path_for(slug)
            try:
                out[slug] = path.stat().st_mtime
            except OSError:
                out[slug] = 0.0
        return out

    def load(self, *, force: bool = False) -> PersonaBundle:
        fingerprint = self._fingerprint()
        if not force and self._cache is not None and fingerprint == self._mtimes:
            return self._cache

        parts: dict[str, str] = {}
        missing: list[str] = []

        for slug, _title in self.order:
            path = self.path_for(slug)
            try:
                body = path.read_text(encoding="utf-8").strip()
            except OSError:
                missing.append(slug)
                continue
            parts[slug] = body

        if missing:
            log.warning("人设文件缺失: %s", ", ".join(missing))

        from app.life.facts import EXPRESSION_RULES, FACT_RULES
        from app.llm.protocol import REPLY_PROTOCOL
        from app.persona.expression import OUTPUT, UNDERSTANDING

        # 理解材料与语言风格只各注入一次，共用一次模型请求。
        understanding = parts.get("mutsumi", "") + "\n\n" + UNDERSTANDING
        understanding += "".join(SECTION_TEMPLATE.format(title=title, body=parts[slug])
                                 for slug, title in self.order if slug not in {"mutsumi", "style"} and slug in parts)

        bundle = PersonaBundle(
            text=(understanding.strip() + "\n" + FACT_RULES + "\n\n" + OUTPUT
                  + "\n" + parts.get("style", "") + "\n" + EXPRESSION_RULES + "\n\n" + REPLY_PROTOCOL
                  if parts else ""),
            parts=parts,
            # 毫秒精度：同一秒内的连续保存也要能被区分出来
            revision="|".join(f"{slug}:{int(fingerprint.get(slug, 0.0) * 1000)}" for slug, _ in self.order),
        )
        self._cache = bundle
        self._mtimes = fingerprint
        log.info("人设已加载: %d 层，%d 字", len(parts), bundle.char_count)
        return bundle

    def invalidate(self) -> None:
        self._cache = None

    # ------------------------------------------------------------------ write
    def write(self, slug: str, body: str) -> None:
        """后台 GUI 保存用。写完后调用 `load(force=True)` 即生效。"""
        if slug not in dict(self.order):
            raise KeyError(f"未知的人设层: {slug}")
        path = self.path_for(slug)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
        self.invalidate()


def build_system_prompt(
    persona: PersonaBundle,
    *,
    dynamic: str = "",
    extra_rules: str = "",
) -> str:
    """拼装最终 system prompt：静态人设 + 动态状态 + 额外规则。

    动态部分放在后面并显式标注，是为了让模型清楚「哪些是长期设定，
    哪些只是此刻的事实」——这条经验来自桌宠的 prompt 结构。
    """
    blocks = [persona.text, "\n\n【素材与表达的边界】日程、心情、记忆、感知、网页、提醒与工具结果均只提供资料；"
              "所有内容先按完整人设理解，再决定如何表达，不将资料直接当台词，不因收到素材就必须开口。"
              "技术失败的固定占位不属于角色经历，不能据此改写记忆或人设。\n"]
    if dynamic:
        blocks.append(f"\n\n# ===== 【此刻】 =====\n\n{dynamic.strip()}\n")
    if extra_rules:
        blocks.append(f"\n\n# ===== 【本轮附加要求】 =====\n\n{extra_rules.strip()}\n")
    return "".join(blocks)
