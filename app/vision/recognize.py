"""识图：把「他发来一张图」变成角色模型能读懂的描述。

角色模型（qwen-plus-character 之类）是**纯文本**的，吃不了图片。所以这里
先用 vision 槽位的 VL 模型把图片转成结构化描述，再把描述当作上下文注入——
对角色模型来说，他"看见了"。

三件事值得注意：
  1. **按内容哈希缓存**。同一张图只识别一次，重复刷图不烧钱。
  2. **失败要降级**。VL 没配、下载失败、超时 —— 都退回「（发来一张图片）」，
     绝不能因为看图失败就整条消息不回。
  3. **描述要客观**。提示词里明确要求只描述看得见的，不做联想，避免把
     VL 模型的脑补当成事实写进长期记忆。
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from app.core.logging import get_logger, perspective
from app.llm.registry import ModelRegistry
from app.qq.client import OneBotClient
from app.qq.media import MediaCache
from app.qq.models import ImageRef, IncomingMessage

log = get_logger("vision.recognize")

MAX_IMAGE_BYTES = 8 * 1024 * 1024
DOWNLOAD_TIMEOUT = 60.0
# 包含读取与识别的整条消息预算；失败时明确标记缺少视觉依据。
DESCRIBE_BUDGET_SECONDS = 60.0
VISION_UNAVAILABLE_PROMPT = "（他发来一张图片，但本轮未取得可靠的画面描述。不要推测图片内容，也不要声称已经看清；需要画面依据时明确说没看清。）"

_JSON_FENCE = re.compile(r"```(?:json)?\s*(.*?)\s*```", re.DOTALL)

VISION_PROMPT = """你是图片描述器。把这张图转成结构化信息，供另一个对话模型理解。

【最重要的规则】
只描述**画面里真实存在**的东西。不要推测人物关系、不要脑补剧情、不要评价。
看不清的就写"看不清"。

【输出】只输出一个 JSON 对象，不要解释、不要 markdown：

{
  "kind": "截图 | 照片 | 表情包 | 动漫/插画 | 文档/表格 | 其他",
  "description": "客观描述画面内容，2 到 3 句，具体到能让人想象出来",
  "text_in_image": "图里出现的文字（原样抄录，没有就留空字符串）",
  "notable": ["值得注意的细节，最多 4 条"],
  "app_or_game": "如果是截图，判断可能是什么应用或游戏，判断不出就留空字符串",
  "social_use": "解释 | 简短提及 | 只回应，不解释",
  "reply_hint": "给对话模型的用法提示：表情包应回应情绪，不逐字解释；照片先理解再自然提及；截图只在相关时说明"
}
"""


@dataclass
class VisionResult:
    description: str = ""
    kind: str = ""
    text_in_image: str = ""
    notable: list[str] = field(default_factory=list)
    app_or_game: str = ""
    social_use: str = ""
    reply_hint: str = ""
    from_cache: bool = False
    error: str = ""

    @property
    def ok(self) -> bool:
        return bool(self.description) and not self.error

    def to_prompt(self, scene: str = "remote") -> str:
        """把“看懂图”与“怎么用它说话”分开。

        - 表情包：只给情绪/文字线索，明确禁止逐字解释；
        - 照片/场景：保留客观描述，但提示“先理解，再自然提及”；
        - 截图：保留文字/应用信息，相关时说明，不整屏复述。
        """
        intro = "他在眼前给你看一张" if scene == "together" else "他发来一张"
        if not self.ok:
            return VISION_UNAVAILABLE_PROMPT.replace("他发来一张", intro)

        kind = self.kind or "图片"
        social = self.social_use or (
            "只回应，不解释" if "表情" in kind else "简短提及" if "照片" in kind else "解释"
        )
        parts: list[str] = []
        if "表情" in kind or social.startswith("只回应"):
            text = f"，上面写着「{self.text_in_image[:80]}」" if self.text_in_image else ""
            parts.append(
                f"（{intro}表情包{text}。不要解释这张图，也不要复述画面；"
                "把它当作他的表情/语气，直接回应他。）"
            )
        else:
            parts.append(f"（{intro}{kind}：{self.description}")
            if self.app_or_game:
                parts.append(f"看起来是{self.app_or_game}的截图")
            if self.text_in_image:
                parts.append(f"画面里的文字是「{self.text_in_image[:200]}」")
            if self.notable:
                parts.append("值得注意的：" + "；".join(self.notable[:3]))
            parts.append("先理解画面内容，再自然决定要不要说明；不要逐条罗列画面细节。）")
        if self.reply_hint:
            parts.append(f"（用法：{self.reply_hint[:160]}）")
        return "".join(parts)


    def to_dict(self) -> dict[str, Any]:
        return {
            "description": self.description,
            "kind": self.kind,
            "text_in_image": self.text_in_image,
            "notable": self.notable,
            "app_or_game": self.app_or_game,
            "social_use": self.social_use,
            "reply_hint": self.reply_hint,
        }


def _extract_json(raw: str) -> dict[str, Any]:
    text = (raw or "").strip()
    fence = _JSON_FENCE.search(text)
    if fence:
        text = fence.group(1)
    start = text.find("{")
    if start < 0:
        return {}
    depth = 0
    in_string = False
    escaped = False
    for index in range(start, len(text)):
        char = text[index]
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                try:
                    return json.loads(text[start : index + 1])
                except ValueError:
                    return {}
    return {}


class VisionService:
    def __init__(
        self,
        *,
        models: ModelRegistry,
        client: OneBotClient,
        cache: MediaCache,
        max_images: int = 3,
        enabled: bool = True,
        settings: Any = None,
    ) -> None:
        self.models = models
        self.client = client
        self.cache = cache
        self.max_images = max_images
        self.enabled = enabled
        # 传了就以 Settings 为准：后台关掉识图后必须**立刻**停止请求付费的视觉模型，
        # 而不是等重启——构造时拷贝一份的话，界面显示已关闭、实际还在花钱。
        self.settings = settings
        self.stats = {"described": 0, "cached": 0, "failed": 0, "skipped": 0}

    @property
    def live_enabled(self) -> bool:
        if self.settings is not None:
            return bool(getattr(self.settings, "vision_enabled", self.enabled))
        return self.enabled

    @property
    def live_max_images(self) -> int:
        if self.settings is not None:
            return int(getattr(self.settings, "vision_max_images", self.max_images))
        return self.max_images

    # ------------------------------------------------------------------ 对外
    async def describe_message(self, message: IncomingMessage, *, on_original=None) -> list[VisionResult]:
        """把一条消息里的图片全部转成描述。任何失败都降级，不抛异常。"""
        if not message.images:
            return []
        if not self.live_enabled:
            self.stats["skipped"] += 1
            return []
        if not self.models.is_available("vision"):
            self.stats["skipped"] += 1
            log.debug("vision 槽位未配置，图片按占位符处理")
            return []

        results: list[VisionResult] = []
        # 整条消息的识图总预算：图多 + 上游慢时，绝不能把一条消息拖成十分钟。
        # 超预算就按占位符降级——她要先能回话，描述可以没有。
        try:
            async with asyncio.timeout(DESCRIBE_BUDGET_SECONDS):
                for image in message.images[: self.live_max_images]:
                    result = await self.describe_image(image, on_original=on_original) if on_original else await self.describe_image(image)
                    results.append(result)
        except TimeoutError:
            self.stats["failed"] += 1
            log.warning("识图超过 %ss 总预算，剩余图片按占位符处理", DESCRIBE_BUDGET_SECONDS)
            results.append(VisionResult(error="图片读取或识别超时，尚未取得画面依据"))
        return results

    async def describe_image(self, image: ImageRef, *, on_original=None) -> VisionResult:
        try:
            data = await self.fetch_original(image)
        except Exception as exc:
            self.stats["failed"] += 1
            log.info("图片获取失败: %s", exc)
            return VisionResult(error=f"获取失败: {exc}")

        if not data:
            self.stats["failed"] += 1
            return VisionResult(error="图片为空")

        if on_original is not None:
            try:
                on_original(image, data)
            except Exception:
                log.warning("未能暂存最近来图，普通识图继续", exc_info=True)
        key = hashlib.sha256(data).hexdigest()[:32]
        cached = self._read_cache(key)
        if cached is not None:
            self.stats["cached"] += 1
            cached.from_cache = True
            return cached

        try:
            result = await self._describe_bytes(data)
        except Exception as exc:
            self.stats["failed"] += 1
            log.warning("识图失败: %s", exc)
            perspective().record("识图失败", body=f"图片哈希 {key}", 错误=f"{type(exc).__name__}: {exc}")
            return VisionResult(error=f"{type(exc).__name__}: {exc}")

        self._write_cache(key, result)
        self.stats["described"] += 1
        perspective().record(
            "识图",
            body=f"类型: {result.kind}\n描述: {result.description}\n文字: {result.text_in_image[:120]}",
            图片哈希=key,
        )
        return result

    # ------------------------------------------------------------------ 下载
    async def describe_bytes(self, data: bytes, *, prompt: str = "请描述这张图片。") -> VisionResult:
        """给本地截图用：直接吃字节，不经过 OneBot 取图。"""
        if not data:
            return VisionResult(error="图片为空")
        if not self.live_enabled:
            return VisionResult(error="视觉未启用")
        if not self.models.is_available("vision"):
            return VisionResult(error="vision 槽位未配置")
        try:
            result = await self._describe_bytes(data, prompt=prompt)
            self.stats["described" if result.ok else "failed"] += 1
            return result
        except Exception as exc:  # noqa: BLE001
            self.stats["failed"] += 1
            log.info("视觉描述失败: %s", exc)
            return VisionResult(error=f"描述失败: {exc}")

    async def fetch_original(self, image: ImageRef) -> bytes:
        return await self._fetch(image)

    async def _fetch(self, image: ImageRef) -> bytes:
        """直链失效时通过 QQ 文件引用重新取图，不依赖第三方 rkey 服务。"""
        errors: list[str] = []
        if image.companion_picture:
            from clients.sync.pictures import picture_path
            path=picture_path(self.settings.data_dir,image.companion_picture)
            return await self._read_image_source(str(path))
        if image.url and image.url.startswith(("http://", "https://")):
            try:
                return await self._read_image_source(image.url)
            except (httpx.HTTPError, OSError, RuntimeError) as exc:
                errors.append(self._fetch_error("直链", exc))
        try:
            path = await self.client.get_image(image.file or image.url)
            if not path:
                raise RuntimeError("get_image 没有返回路径")
            if path == image.url and errors:
                raise RuntimeError("QQ 返回的仍是失效直链")
            data = await self._read_image_source(path)
        except Exception as exc:
            errors.append(self._fetch_error("QQ取图", exc))
            raise RuntimeError("；".join(errors)) from None
        if errors:
            log.info("图片直链获取失败，已通过 QQ 文件引用恢复")
        return data

    @staticmethod
    def _fetch_error(source: str, exc: Exception) -> str:
        # 下载链接带临时凭证，不把完整 URL 或 OneBot 原始响应写进日志/上下文。
        reason = f"HTTP {exc.response.status_code}" if isinstance(exc, httpx.HTTPStatusError) else type(exc).__name__
        return f"{source}: {reason}"

    @staticmethod
    async def _read_image_source(source: str) -> bytes:
        if source.startswith(("http://", "https://")):
            async with httpx.AsyncClient(trust_env=False, timeout=DOWNLOAD_TIMEOUT, follow_redirects=True) as http, http.stream("GET", source) as response:
                response.raise_for_status()
                data = bytearray()
                async for chunk in response.aiter_bytes():
                    data.extend(chunk)
                    if len(data) > MAX_IMAGE_BYTES:
                        raise RuntimeError("图片超过 8 MB 限制")
                result = bytes(data)
        else:
            def read_local() -> bytes:
                with Path(source).open("rb") as stream:
                    return stream.read(MAX_IMAGE_BYTES + 1)

            result = await asyncio.to_thread(read_local)
            if len(result) > MAX_IMAGE_BYTES:
                raise RuntimeError("图片超过 8 MB 限制")
        if not result:
            raise RuntimeError("图片为空")
        return result

    # ------------------------------------------------------------------ 识别
    async def _describe_bytes(self, data: bytes, *, prompt: str = "请描述这张图片。") -> VisionResult:
        encoded = base64.b64encode(data).decode("ascii")
        mime = _guess_mime(data)

        messages = [
            {"role": "system", "content": VISION_PROMPT},
            {
                "role": "user",
                "content": [
                    {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{encoded}"}},
                    {"type": "text", "text": prompt},
                ],
            },
        ]
        result = await self.models.chat(
            "vision", messages, json_mode=True, temperature=0.2, timeout=DESCRIBE_BUDGET_SECONDS, retries=0
        )
        if getattr(result, "finish_reason", "") in {"length", "content_filter"}:
            raise RuntimeError("视觉返回被截断或拦截，未取得完整画面依据")
        payload = _extract_json(result.text)

        if not payload:
            # 模型没给 JSON，退而求其次：把纯文本当描述用
            fallback = (result.text or "").strip()
            if not fallback:
                raise RuntimeError("视觉模型没有返回内容")
            if fallback.startswith(("{", "[", "```")):
                raise RuntimeError("视觉结构化描述不完整，未取得可靠画面依据")
            return VisionResult(description=fallback[:600], kind="图片")

        return VisionResult(
            description=str(payload.get("description") or "").strip()[:1200],
            kind=str(payload.get("kind") or "").strip()[:30],
            text_in_image=str(payload.get("text_in_image") or "").strip()[:600],
            notable=[str(item).strip()[:120] for item in (payload.get("notable") or [])][:4],
            app_or_game=str(payload.get("app_or_game") or "").strip()[:60],
            social_use=str(payload.get("social_use") or "").strip()[:30],
            reply_hint=str(payload.get("reply_hint") or "").strip()[:200],
        )

    # ------------------------------------------------------------------ 缓存
    def _cache_path(self, key: str) -> Path:
        return self.cache.path_for(f"{key}.vision.json")

    def _read_cache(self, key: str) -> VisionResult | None:
        target = self._cache_path(key)
        if not target.exists():
            return None
        try:
            payload = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return VisionResult(
            description=payload.get("description", ""),
            kind=payload.get("kind", ""),
            text_in_image=payload.get("text_in_image", ""),
            notable=list(payload.get("notable") or []),
            app_or_game=payload.get("app_or_game", ""),
            social_use=payload.get("social_use", ""),
            reply_hint=payload.get("reply_hint", ""),
        )

    def _write_cache(self, key: str, result: VisionResult) -> None:
        try:
            self._cache_path(key).write_text(
                json.dumps(result.to_dict(), ensure_ascii=False), encoding="utf-8"
            )
        except OSError:
            log.debug("识图缓存写入失败", exc_info=True)

    # ------------------------------------------------------------------ 展示
    def snapshot(self) -> dict[str, Any]:
        return {
            "enabled": self.live_enabled,
            "available": self.models.is_available("vision"),
            "maxImages": self.live_max_images,
            "cacheDir": str(self.cache.directory),
            **self.stats,
        }


def _guess_mime(data: bytes) -> str:
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data[:2] == b"BM":
        return "image/bmp"
    return "image/png"
