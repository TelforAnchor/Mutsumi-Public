"""媒体资源：表情包库与图片缓存。

表情包支持**两种**命名方式，同时生效：

  1. **文件名即语义标签**（推荐）：`data/stickers/递黄瓜.png` 的标签就是「递黄瓜」。
     模型可以直接在回复里点名 `send_sticker: "递黄瓜"`，最自然。
  2. **目录名即情绪标签**（兼容旧结构）：`data/stickers/shy/01.png`，
     目录名 `shy` 就是情绪标签，按情绪随机抽。

发送时先按标签精确匹配，匹配不到再退回情绪目录。都找不到就静默跳过——
表情包是锦上添花，缺了绝不能影响正常回复。
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.core.logging import get_logger

log = get_logger("qq.media")

IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"}

# 情绪标签 → 找不到时依次回退的目录（旧的情绪目录结构用）
FALLBACKS: dict[str, tuple[str, ...]] = {
    "shy": ("silent", "calm"),
    "happy": ("calm",),
    "sad": ("silent", "calm"),
    "worried": ("calm",),
    "surprised": ("calm",),
    "tired": ("silent", "calm"),
    "annoyed": ("silent",),
    "silent": ("calm",),
    "calm": (),
}

# 英文情绪 → 可能的中文文件名。
#
# 模型的 `emotion` 字段是英文（calm / happy / shy …），而大家给表情包起名往往用中文
# （开心.jpg、伤心.jpg）。不翻译的话标签永远匹配不上，`_resolve()` 就只能走
# 「随便发一张」——每次概率一过就甩一张跟当下情绪毫无关系的图，
# 看起来就像在乱发表情，而不是「偶尔发一张合适的」。
EMOTION_TAGS: dict[str, tuple[str, ...]] = {
    "happy": ("开心", "高兴", "笑", "欢喜"),
    "shy": ("害羞", "喜欢", "脸红"),
    "sad": ("伤心", "难过", "低落"),
    "worried": ("担心", "疑惑", "不安"),
    "surprised": ("惊讶", "吃惊", "震惊"),
    "tired": ("无聊", "无奈", "累", "困"),
    "annoyed": ("无奈", "无语", "生气"),
    "calm": ("平静", "发呆", "等待"),
    "silent": ("沉默", "无语", "等待"),
}


@dataclass
class StickerLibrary:
    directory: Path
    enabled: bool = True
    # 每条回复附带表情包的概率。默认压得很低——表情包是点缀，不是主菜。
    probability: float = 0.05
    # 传了 `settings` 就以它为准（GUI 一改立刻生效）。
    #
    # 为什么不只用构造时拷进来的 enabled/probability：后台保存配置改的是 Settings
    # 实例，组件里的副本不会跟着变。于是「关闭表情包」提示已生效、页面也显示关闭，
    # 回复却照样夹表情包——两个字段各说各话。
    settings: Any = field(default=None, repr=False)
    # 文件名（不含扩展名）→ 文件。这是「标签」的主要来源。
    _by_tag: dict[str, Path] = field(default_factory=dict, repr=False)
    # 子目录名 → 文件列表。兼容旧的情绪目录结构。
    _by_emotion: dict[str, list[Path]] = field(default_factory=dict, repr=False)
    _recent: list[Path] = field(default_factory=list, repr=False)

    @property
    def live_enabled(self) -> bool:
        if self.settings is not None:
            return bool(getattr(self.settings, "sticker_enabled", self.enabled))
        return self.enabled

    @property
    def live_probability(self) -> float:
        if self.settings is not None:
            return float(getattr(self.settings, "sticker_probability", self.probability))
        return self.probability

    def __post_init__(self) -> None:
        self.directory = Path(self.directory)
        self.reload()

    # ------------------------------------------------------------------ 索引
    def reload(self) -> int:
        """重新扫描目录。返回收录的图片总数。"""
        self._by_tag.clear()
        self._by_emotion.clear()
        if not self.directory.exists():
            return 0

        for entry in sorted(self.directory.iterdir()):
            if entry.is_file() and entry.suffix.lower() in IMAGE_SUFFIXES:
                # 扁平结构：文件名就是标签
                self._by_tag[entry.stem] = entry
            elif entry.is_dir():
                files = [
                    path
                    for path in sorted(entry.iterdir())
                    if path.is_file() and path.suffix.lower() in IMAGE_SUFFIXES
                ]
                if files:
                    self._by_emotion[entry.name.lower()] = files

        total = self.total
        if total:
            log.info(
                "表情包库: 标签 %d 个 / 情绪目录 %d 个 / 共 %d 张",
                len(self._by_tag),
                len(self._by_emotion),
                total,
            )
        return total

    def emotions(self) -> dict[str, int]:
        """给后台看的分类统计（标签 + 情绪目录）。"""
        out = {tag: 1 for tag in sorted(self._by_tag)}
        out.update({name: len(files) for name, files in sorted(self._by_emotion.items())})
        return out

    @property
    def total(self) -> int:
        return len(self._by_tag) + sum(len(files) for files in self._by_emotion.values())

    def tags(self) -> list[str]:
        """可供模型点名的标签列表（来自扁平文件名）。"""
        return sorted(self._by_tag)

    # ------------------------------------------------------------------ 抽取
    def pick(self, name: str, *, roll: float | None = None) -> Path | None:
        """按标签 / 情绪抽一张。

        `name` 一般是模型返回的 `send_sticker`，没有就传情绪。
        返回 None 表示这次不发（概率没过 / 没有可用素材）。
        """
        if not self.live_enabled or not self.total:
            return None

        chance = random.random() if roll is None else roll
        # `>=` 而不是 `>`：概率设成 0 必须等于「从不发」。
        # 用 `>` 时 roll 恰好等于 0 仍会抽中一张——概率 0 就不再是 0。
        if chance >= self.live_probability:
            return None

        chosen = self._resolve((name or "").strip())
        if chosen is None:
            return None

        self._recent.append(chosen)
        if len(self._recent) > 10:
            self._recent = self._recent[-10:]
        return chosen

    def _resolve(self, key: str) -> Path | None:
        # 1) 标签精确匹配（含大小写兜底）——模型点名要的那张
        if key in self._by_tag:
            return self._by_tag[key]
        lowered = key.lower()
        for tag, path in self._by_tag.items():
            if tag.lower() == lowered:
                return path

        # 2) 英文情绪翻成中文标签再找（模型给 emotion，用户用中文命名）
        #
        # 精确命中（开心）和「标签里含这个词」（开心2、疲惫、困倦）要**一起进池子**。
        # 分两步做的话，只要有一个精确命中就再也轮不到靠包含关系才对上的图。
        candidates = EMOTION_TAGS.get(lowered, ())
        pool = [
            path
            for tag, path in self._by_tag.items()
            if tag in candidates or any(name in tag for name in candidates)
        ]
        if pool:
            return random.choice(pool)

        # 3) 情绪目录（旧结构）
        for emotion in (lowered, *FALLBACKS.get(lowered, ())):
            files = self._by_emotion.get(emotion)
            if files:
                return self._pick_avoiding_repeat(files)

        # 4) 对不上就不发。
        #
        # 这里以前是「退而求其次：随便发一张」，于是每次概率闸门一过，她就甩出一张
        # 跟当下情绪毫无关系的图。**一张不对味的表情包比不发表情包更糟**——
        # 用户感受到的「表情包概率太高」有一半是这么来的。
        # 想让它发得出来，把文件名起成情绪词（开心/伤心/疑惑…）就行。
        log.debug("表情包对不上：%r（标签 %s）", key, list(self._by_tag)[:6])
        return None

    def _pick_avoiding_repeat(self, files: list[Path]) -> Path:
        """避免连着两次发同一张。"""
        pool = [item for item in files if item not in self._recent[-3:]] or files
        return random.choice(pool)

    @staticmethod
    def to_segment(path: Path):
        """把本地表情包变成 OneBot 图片段。

        用 `file://` 而不是 base64：图片和 NapCat 在同一台机器上，走本地路径
        既省流量也省内存。将来若把机器人部署到远端，这里再换成 base64。
        """
        from app.qq.models import image_segment

        return image_segment(path.resolve().as_uri())

    def snapshot(self) -> dict[str, object]:
        return {
            "enabled": self.live_enabled,
            "probability": self.live_probability,
            "directory": str(self.directory),
            "total": self.total,
            "tags": self.tags()[:80],
            "emotions": self.emotions(),
        }


class MediaCache:
    """收到的图片下载后的落盘位置。

    Phase 6 用它做「同一张图只识别一次」的缓存。
    """

    def __init__(self, directory: Path) -> None:
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)

    def path_for(self, key: str) -> Path:
        return self.directory / key

    def exists(self, key: str) -> bool:
        return self.path_for(key).exists()

    def write(self, key: str, data: bytes) -> Path:
        target = self.path_for(key)
        target.write_bytes(data)
        return target

    def read(self, key: str) -> bytes | None:
        target = self.path_for(key)
        return target.read_bytes() if target.exists() else None

    def cleanup(self, *, keep_mb: int = 512) -> int:
        """超出容量时按修改时间删最旧的。返回删除数量。"""
        files = [path for path in self.directory.iterdir() if path.is_file()]
        total = sum(path.stat().st_size for path in files)
        limit = keep_mb * 1024 * 1024
        if total <= limit:
            return 0
        files.sort(key=lambda path: path.stat().st_mtime)
        removed = 0
        while total > limit and files:
            oldest = files.pop(0)
            try:
                total -= oldest.stat().st_size
                oldest.unlink()
                removed += 1
            except OSError:
                continue
        return removed
