"""Translate an image idea, call the selected provider, and record local usage."""

from __future__ import annotations

import asyncio
import base64
import ipaddress
import json
import re
import socket
import sqlite3
from contextlib import closing, nullcontext
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timedelta
from io import BytesIO
from pathlib import Path
from time import perf_counter
from typing import Any, Literal
from urllib.parse import quote

import httpx
from PIL import Image, ImageOps

from app.config import Settings
from app.core.clock import Clock
from app.core.logging import get_logger
from app.llm.budget import thinking_profile
from app.llm.registry import ModelRegistry
from app.memory.db import Database
from app.vision.recognize import MAX_IMAGE_BYTES
from clients.sync.pictures import picture_path, store_picture

log = get_logger(__name__)

PROVIDER_PRESETS = {
    "minimax": {
        "label": "MiniMax-H3-Image（推荐 · 约¥0.12-0.18/张）",
        "base_url": "https://api.minimaxi.com/v1",
        "model": "MiniMax-H3-Image",
        "unit_price_cny": 0.15,
    },
    "qwen": {
        "label": "阿里云百炼 / 千问 Token Plan（Qwen-Image-3.0-Pro）",
        "base_url": "https://dashscope.aliyuncs.com/api/v1",
        "model": "qwen-image-3.0-pro",
        "unit_price_cny": 0.22,
    },
    "openai_compat": {
        "label": "豆包 Seedream / OpenAI 兼容（约¥0.20-0.25/张）",
        "base_url": "https://ark.cn-beijing.volces.com/api/v3",
        "model": "doubao-seedream-4-5-251128",
        "unit_price_cny": 0.25,
    },
    "gemini": {
        "label": "Gemini Nano Banana Flash（1K 约¥0.25/张）",
        "base_url": "https://generativelanguage.googleapis.com/v1beta",
        "model": "gemini-2.5-flash-image-preview",
        "unit_price_cny": 0.25,
    },
}

StyleMode = Literal["scenery_pov", "photo_2_5d", "anime_2d"]
StyleHint = Literal["auto", "scenery_pov", "photo_2_5d", "anime_2d"]
Outfit = Literal["casual", "school", "guitar", "none"]
AspectRatio = Literal["3:4", "4:3", "1:1", "16:9"]

PIXEL_SIZES = {
    "1k": {"3:4": "1024x1360", "4:3": "1360x1024", "1:1": "1024x1024", "16:9": "1360x768"},
    "2k": {"3:4": "1536x2048", "4:3": "2048x1536", "1:1": "2048x2048", "16:9": "2048x1152"},
}

CHARACTER_REF = "character_face.jpg"
OUTFIT_REFS = {"casual": "outfit_casual.jpg", "school": "outfit_school.jpg", "guitar": "outfit_guitar.jpg"}
STYLE_REFS = ("style_2_5d_1.jpg", "style_2_5d_2.jpg")
REFERENCE_NAMES = frozenset((CHARACTER_REF, *OUTFIT_REFS.values(), *STYLE_REFS))
_OUTDOOR_SCENE = re.compile(
    r"室外|户外|街角|街头|街道|路边|马路|公园|车站|月台|散步|石阶|树影|树荫|天空|雪地|广场|桥上|海边|校门|店门外|"
    r"\b(?:outdoor|outdoors|street|sidewalk|park|station|platform|courtyard|alley|sky|garden path|walking outside)\b",
    re.I,
)


@dataclass(frozen=True)
class ReferencePack:
    character: dict
    outfits: dict[str, dict]
    styles: dict[str, list[dict]]


def reference_path(data_dir: Path, name: str) -> Path | None:
    if name not in REFERENCE_NAMES:
        return None
    directory = data_dir.resolve() / "image-refs"
    path = directory / name
    if path.is_file() and path.resolve() == path:
        return path
    return None


def list_references(data_dir: Path) -> ReferencePack:
    def describe(name: str, kind: str) -> dict:
        path = reference_path(data_dir, name)
        ready = path is not None
        version = int(path.stat().st_mtime_ns) if path is not None else 0
        return {
            "name": name,
            "kind": kind,
            "ready": ready,
            "preview_url": f"/api/image-gen/refs/{name}?v={version}" if ready else None,
        }

    return ReferencePack(
        character=describe(CHARACTER_REF, "character"),
        outfits={outfit: describe(name, "outfit") for outfit, name in OUTFIT_REFS.items()},
        styles={"photo_2_5d": [describe(name, "style") for name in STYLE_REFS]},
    )


def save_reference(data_dir: Path, name: str, encoded: str) -> ReferencePack:
    if name not in REFERENCE_NAMES:
        raise ValueError("不支持的参考图槽位")
    raw = _decode_image(encoded, limit=12 * 1024 * 1024)
    try:
        with Image.open(BytesIO(raw)) as source:
            image = ImageOps.exif_transpose(source).convert("RGB")
            image.thumbnail((1400, 1400), Image.Resampling.LANCZOS)
            directory = data_dir.resolve() / "image-refs"
            directory.mkdir(parents=True, exist_ok=True)
            target = directory / name
            temp = target.with_suffix(".jpg.tmp")
            image.save(temp, format="JPEG", quality=90, optimize=True)
            temp.replace(target)
    except (OSError, Image.DecompressionBombError) as exc:
        raise ValueError("请上传有效的图片文件") from exc
    return list_references(data_dir)


def _normalize_outfit(outfit: str) -> Outfit:
    if outfit in ("school_winter", "school_summer", "school"):
        return "school"
    if outfit in ("casual", "guitar", "none"):
        return outfit
    return "casual"


def select_references(
    data_dir: Path, *, style_mode: str, include_character: bool, outfit: str = "casual", scene_hint: str = "",
) -> list[dict]:
    if not include_character or style_mode == "scenery_pov":
        return []
    pack = list_references(data_dir)
    normalized = _normalize_outfit(outfit)
    clothing = pack.outfits.get(normalized, pack.outfits["casual"])
    if not clothing["ready"]:
        clothing = pack.outfits["casual"]
    references = [pack.character, clothing]
    if style_mode == "photo_2_5d":
        styles = pack.styles["photo_2_5d"]
        chosen = styles[1] if (_OUTDOOR_SCENE.search(scene_hint) and len(styles) > 1 and styles[1]["ready"]) else styles[0]
        references.append(chosen)
    return [ref for ref in references if ref["ready"]]


@dataclass(frozen=True)
class ImageBrief:
    include_character: bool
    style_mode: StyleMode
    outfit: Outfit
    aspect_ratio: AspectRatio
    prompt: str
    negative_prompt: str
    summary: str


_CHARACTER = (
    "Wakaba Mutsumi, a slender teenage Japanese anime girl with long straight pale mint-green hair reaching past her shoulders, blunt bangs, "
    "pale mint-green eyebrows and pale mint-green eyelashes matching her hair color, "
    "a small silver hairpin on her left side, calm golden-amber eyes, and delicate small anime girl hands and slim wrists"
)
_STYLE = {
    "scenery_pov": (
        "Candid first-person still-life or environmental photograph captured with a rear phone camera. "
        "Focus solely on inanimate everyday objects and natural surroundings, authentic textures, "
        "gentle depth of field and natural ambient light."
    ),
    "photo_2_5d": (
        f"{_CHARACTER}. Crisp flat 2D cel-shaded Japanese anime linework throughout the figure and clothing, "
        "seamlessly integrated into a real photographic background. Match the camera perspective, ambient "
        "color temperature, contact shadows, depth of field and fine film grain."
    ),
    "anime_2d": (
        f"Delicate, detailed Japanese 2D anime illustration of {_CHARACTER}. Crisp lineart, soft natural lighting, "
        "expressive composition and a fully illustrated background."
    ),
}
_NEGATIVE = {
    "scenery_pov": "people, character, anime girl, selfie, portrait, hands, fingers, wrists, arms, human, person, sleeves, human reflection, male, masculine, cartoon, CGI, watermark",
    "photo_2_5d": (
        "3D CGI character, plastic skin, realistic skin tones, semi-realistic, photoreal human face, photorealistic hands, photorealistic arms, realistic human skin, human hands, "
        "masculine, male, man, boy, androgynous, thick wrists, menswear, black eyebrows, dark eyelashes, halo, pasted-in edges, mismatched shadows, watermark"
    ),
    "anime_2d": "3D render, photographic background, plastic skin, masculine, male, black eyebrows, dark eyelashes, halo, muddy linework, watermark",
}
_CLOTHING = {
    "casual": "Mutsumi wears understated feminine casual everyday clothes matching her casual reference.",
    "school": "Mutsumi wears her Tsukinomori Girls' Academy school uniform matching her school reference.",
    "guitar": "Mutsumi wears understated feminine casual practice clothes with her pastel pink 7-string electric guitar.",
    "none": "",
}
_NO_CHARACTER = re.compile(
    r"不出镜|不入镜|不露脸|不要.{0,5}(人物|角色|自拍)|无人|纯景物|"
    r"\b(?:no (?:people|person|characters?|selfies?)|without (?:people|characters?|mutsumi)|"
    r"off.camera|out of frame|scenery only|still.life)\b", re.I,
)
_IN_FRAME = re.compile(
    r"出镜|入镜|入画|自拍|看看你(?!的)|看看你的(?:脸|样子|表情|穿搭)|合照|全身照|半身照|人像|肖像|拍.{0,4}(?:自己|小睦|若叶睦)|"
    r"\b(?:selfie|portrait(?! (?:orientation|format|aspect))|(?:me|mutsumi) in the (?:frame|shot)|"
    r"(?:picture|photo|shot) of (?:me|mutsumi)|featuring mutsumi)\b|"
    r"\b(?:(?:picture|photo|shot) of|featuring) her\b(?=\s*(?:$|[,.!?)]|standing\b|sitting\b|holding\b))", re.I,
)
_ANIME = re.compile(r"纯二次元|二次元|动漫画风|动画风|\b(?:2d anime|anime style|anime illustration)\b", re.I)
_OBSERVATION = re.compile(
    r"看到|看见|路过|拍给你看|拍下来|随手拍|给你看看|想给你看|"
    r"\b(?:i saw|i spotted|i passed|i walked past|i noticed|i want to show|my view of|first.person|pov)\b", re.I,
)
_STILL_LIFE = re.compile(
    r"芒果汁|咖啡|饮料|杯子|小店|书店|店面|街角|窗.{0,4}雨|雨.{0,4}窗|水珠|琴头|桌角|桌上|桌面|"
    r"\b(?:juice|coffee|cup|cafe|café|shop|bookstore|rain on|raindrops?|headstock|desk|table|street corner)\b", re.I,
)
_PORTRAIT_ACTION = re.compile(
    r"抱着吉他|弹吉他|练琴|烤面包|站在|坐在|靠在|望[向着窗]|读书|翻书|做饭|"
    r"\b(?:holding|playing) (?:a |her |my |the )?guitar\b|\bbaking bread\b|"
    r"\b(?:mutsumi|she|i) (?:sits?|sitting|stands?|standing|leans?|leaning|reads?|reading|cooks?|cooking|holds?)\b",
    re.I,
)
_BODY_OR_WORN = re.compile(
    r"衣袖|袖口|挽起.{0,4}袖|折.{0,4}袖|(?<![随歌选对水扶])(?<!吉他)手(?!机|表|账|提包|工|写|册|柄|帕|边|套)|"
    r"指尖|指节|胳膊|前臂|(?:勾|拉开|拨开|扣|掀起|拽).{0,3}拉环|握着|捏着|拿着|捧着|端着|按弦|"
    r"衣摆|裙摆|衣领|领口|背影|侧影|侧脸|肩膀|膝盖|脚尖|穿着|戴着|"
    r"\b(?:sleeves?|cuffs?|hands?|fingers?|wrists?|arms?|holding|pinching|grasping|back view|silhouette|skirt|collar|wearing)\b",
    re.I,
)
_CHARACTER_NAME = re.compile(r"\b(?:wakaba|mutsumi|anime girl)\b|小睦|若叶睦", re.I)
_ISO_STAMP = re.compile(r"(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2})?(?:[+-]\d{2}:\d{2}|Z)?)")
_DAYTIME_IDEA = re.compile(
    r"中午|午休|午饭|午餐|便当|早晨|早上|清晨|上午|正午|下午|白天|日光|阳光|晴天|课间|午后|"
    r"\b(?:noon|midday|lunch|lunchtime|bento|morning|afternoon|daytime|sunlight|daylight)\b",
    re.I,
)
_NIGHTTIME_IDEA = re.compile(
    r"夜晚|夜间|晚上|深夜|半夜|午夜|凌晨|夜空|星空|月光|夜景|路灯|台灯|睡前|宵夜|黑天|"
    r"\b(?:night|nighttime|midnight|evening|dark sky|streetlamp|desk lamp|starry)\b",
    re.I,
)


def _night_bounds(ts: datetime) -> tuple[float, float]:
    return (17.75, 5.5) if ts.month in (11, 12, 1, 2) else (18.5, 5.0)


def _is_night_hour(ts: datetime) -> bool:
    hour = ts.hour + ts.minute / 60.0
    dark, dawn = _night_bounds(ts)
    return hour >= dark or hour < dawn


def _extract_timestamp(scene_context: str, now: datetime | None = None) -> datetime | None:
    match = _ISO_STAMP.search(scene_context or "")
    if match:
        try:
            return datetime.fromisoformat(match[1].replace("Z", "+00:00"))
        except ValueError:
            pass
    return now


def _resolve_lighting_timestamp(
    idea: str, scene_context: str, now: datetime | None = None,
) -> tuple[datetime | None, str]:
    ts = _extract_timestamp(scene_context, now)
    cleaned_context = scene_context
    if "拍摄时间" in scene_context or "补发" in scene_context:
        return ts, cleaned_context
    if ts is not None and _is_night_hour(ts) and _DAYTIME_IDEA.search(idea or "") and not _NIGHTTIME_IDEA.search(idea or ""):
        ts = now if (now is not None and not _is_night_hour(now)) else ts.replace(hour=12, minute=0, second=0, microsecond=0)
        cleaned_context = _ISO_STAMP.sub(ts.isoformat(), scene_context or "")
    return ts, cleaned_context


def _lighting_constraints(ts: datetime | None) -> tuple[str, str]:
    if ts is None:
        return "", ""
    hour = ts.hour + ts.minute / 60.0
    dark_hour, _ = _night_bounds(ts)
    clock_label = f"{ts:%H:%M}"
    if _is_night_hour(ts):
        return (
            f"Strict nighttime lighting ({clock_label}): outside any window or outdoors is completely pitch-dark night sky "
            "and the scene is lit only by soft indoor household lamps or dim night streetlamps.",
            "daylight, afternoon sunlight, bright sunny window, blue daytime sky, morning sun",
        )
    if hour >= dark_hour - 1.0:
        return (
            f"Dusk / early evening lighting ({clock_label}): dim fading twilight sky outside with warm indoor lights turning on.",
            "bright midday sunlight, noon blue sky",
        )
    if hour < 8.0:
        return (
            f"Early morning lighting ({clock_label}): cool soft early-morning daylight.",
            "pitch-dark midnight sky",
        )
    return (
        f"Natural daytime ambient lighting ({clock_label}): soft natural daylight fills the scene, with clear outdoor colors and gentle shadows.",
        "nighttime, pitch-dark night sky, midnight, dark night window",
    )


# Remove legacy exclusion phrases before looking for body parts or building a fallback prompt.
_FRAME_EXCLUSIONS = re.compile(
    r"(?:无|没有|不要|不含|不出现|不拍|不露)(?:任何)?(?:人物|角色|人体|人|手指|手腕|手部?|衣袖|自拍)(?:出镜|入镜|入画)?|"
    r"(?:人物|双手|手部?|手指|人)?不(?:出镜|入镜|入画|露脸)|"
    r"\b(?:no|without) (?:visible )?(?:people|persons?|characters?|hands?|fingers?|wrists?|arms?|selfies?)\b",
    re.I,
)
_SCENERY_FIGURE = re.compile(
    r"\b(?:people|persons?|human|man|men|male|masculine|girl|boy|woman|characters?|sleeves?)\b|人物|人像|男性|男人",
    re.I,
)
_NEGATIVE_TEXT = re.compile(r"\b(?:avoid|negative prompt|exclude)\s*[:：]|\b(?:masculine|androgynous|male|black eyebrows|human skin)\b", re.I)


def _frame_choice(idea: str) -> bool | None:
    visible = _FRAME_EXCLUSIONS.sub("", re.split(r"(?i)\b(?:avoid|negative prompt)\s*[:：]", idea, maxsplit=1)[0])
    if _BODY_OR_WORN.search(visible):
        return True
    if _IN_FRAME.search(visible) and not _NO_CHARACTER.search(visible):
        return True
    if _NO_CHARACTER.search(idea) or visible != idea:
        return False
    if _OBSERVATION.search(idea):
        return False
    if _PORTRAIT_ACTION.search(idea):
        return True
    if _STILL_LIFE.search(idea):
        return False
    return None


# The model chooses a subject and framing. Discard clauses that try to supply the live setting.
_SCENE_FACT = re.compile(
    r"时间|地点|天气|衣着|服装|穿|戴着|校服|私服|制服|外套|衬衫|裙子|毛衣|连衣裙|短袖|长袖|卫衣|"
    r"在.{0,10}(?:里|旁|中|外|站|店|场|路|馆|园|市|家|室|厅|楼)|东京|北京|上海|京都|客厅|厨房|校园|"
    r"昨[天晚]|明天|凌晨|清晨|早晨|上午|中午|午后|下午|傍晚|黄昏|晚上|白天|深夜|夜晚|夜景|午夜|正午|"
    r"\d{1,2}[:：点时]\d*|\d{4}[-年]|晴|[雨雪]|阴天|多云|日落|夕阳|月光|阳光|星空|夜空|"
    r"学校|教室|月之森|家中|在家|卧室|房间|公寓|排练室|车站|公园|海边|街道|餐厅|店里|咖啡馆|"
    r"(?:身处|位于|坐在|站在|地点是)|"
    r"\b(?:night\w*|morning|evening|daytime|afternoon|noon|sun\w*|rain\w*|snow\w*|cloudy|"
    r"wear\w*|uniform|dress|clothes|outfit|school|classroom|home|bedroom|beach|at|in)\b", re.I,
)


def photo_composition(idea: str) -> str:
    parts = []
    for part in re.split(r"[，,。；;\n]", idea):
        if _SCENE_FACT.search(part):
            # Keep the direction of a weather shot even when the proposed weather is unverified.
            if "窗外" in part:
                parts.append("透过窗户拍摄窗外")
        elif part.strip():
            parts.append(part.strip())
    return "，".join(parts)


def _outfit(context: str) -> Outfit:
    if re.search(r"吉他|七弦|排练|弹琴|练琴|调弦|拨片|\b(?:guitar|rehearsal|band practice)\b", context, re.I):
        return "guitar"
    if re.search(r"校服|学校|教室|放学|月之森|水手服|\b(?:school uniform|classroom|sailor uniform|school)\b", context, re.I):
        return "school"
    return "casual"


_CONFLICTING_HAIR = re.compile(
    r"(?:,?\s*(?:a\s+)?(?:young\s+)?(?:woman|girl)\s+with\s+(?:short|long|shoulder-length|medium)?\s*"
    r"(?:black|dark|brown|brunette|blonde|blond|red|pink|blue|purple|silver|white|grey|gray)\s+hair\b)"
    r"|(?:,?\s*(?:short|bob)\s+(?:black|dark|brown|mint-green|green)?\s*hair\b)"
    r"|(?:,?\s*(?:black|dark|brown|brunette|blonde|blond|red|pink|blue|purple)\s+hair\b)",
    re.I,
)
_CONFLICTING_2D_NEG = re.compile(r"\b(?:anime|cartoon|2d(?:\s+flat)?\s+illustration|2d|illustration|cel[- ]?shaded?)\b", re.I)
_CONFLICTING_REAL_SKIN = re.compile(r",?\s*(?:photo)?realistic\s+skin(?:\s+tones?)?(?:\s+blended\s+with\s+anime\s+aesthetics)?", re.I)


def _sanitize_scene_and_negative(style: StyleMode, scene: str, negative: str) -> tuple[str, str]:
    clean_scene = _FRAME_EXCLUSIONS.sub("", scene).strip()
    clean_scene = "\n".join(_NEGATIVE_TEXT.split(line, maxsplit=1)[0] for line in clean_scene.splitlines()).strip()
    if style == "scenery_pov":
        clean_scene = _CHARACTER_NAME.sub("", clean_scene)
        clean_scene = _SCENERY_FIGURE.sub("", clean_scene)
        clean_scene = _BODY_OR_WORN.sub("", clean_scene)
    else:
        clean_scene = _CONFLICTING_HAIR.sub("", clean_scene)
        clean_scene = _CONFLICTING_REAL_SKIN.sub("", clean_scene)
        clean_scene = re.sub(r"\s{2,}", " ", clean_scene).replace(" ,", ",").strip(" ,")
    neg_parts = [part.strip() for part in negative.split(",") if part.strip()]
    if style != "scenery_pov":
        neg_parts = [part for part in neg_parts if not _CONFLICTING_2D_NEG.search(part)]
    return clean_scene, ", ".join(dict.fromkeys(neg_parts))


def _make_brief(
    style: StyleMode, outfit: Outfit, aspect: AspectRatio, scene: str, summary: str, negative: str = "",
    *, timestamp: datetime | None = None,
) -> ImageBrief:
    clean_scene, clean_extra_neg = _sanitize_scene_and_negative(style, scene, negative)
    light_prompt, light_neg = _lighting_constraints(timestamp)
    base_neg = [part.strip() for part in _NEGATIVE[style].split(",") if part.strip()]
    extra_neg = [part.strip() for part in ",".join(filter(None, (clean_extra_neg, light_neg))).split(",") if part.strip()]
    merged_neg = ", ".join(dict.fromkeys((*base_neg, *extra_neg)))
    return ImageBrief(
        style != "scenery_pov", style, outfit, aspect,
        " ".join(filter(None, (_STYLE[style], _CLOTHING[outfit], light_prompt, clean_scene))),
        merged_neg, summary,
    )


def _heuristic_brief(
    idea: str, *, style_hint: StyleHint = "auto", mood: str = "", activity: str = "", scene_context: str = "",
    now: datetime | None = None, outfit_hint: Outfit | None = None,
) -> ImageBrief:
    if style_hint != "auto":
        style = style_hint
    elif not _frame_choice(idea):
        style = "scenery_pov"
    else:
        style = "anime_2d" if _ANIME.search(idea) else "photo_2_5d"
    outfit = "none" if style == "scenery_pov" else outfit_hint or _outfit(f"{idea} {activity} {scene_context}")
    aspect: AspectRatio = "4:3" if style == "scenery_pov" else "3:4"
    if re.search(r"16:9|全景|宽幅|panorama|wide shot", idea, re.I):
        aspect = "16:9"
    elif re.search(r"1:1|方形|square crop", idea, re.I):
        aspect = "1:1"
    scene = [f"Shot subject and moment: {idea}"]
    ts, cleaned_context = _resolve_lighting_timestamp(idea, scene_context, now)
    if cleaned_context and (_ISO_STAMP.search(cleaned_context) or style != "scenery_pov" or _frame_choice(cleaned_context) is not True):
        scene.append(f"Setting: {cleaned_context}")
    if mood:
        scene.append(f"Subtle visual mood: {mood}")
    if activity and style != "scenery_pov":
        scene.append(f"Activity context: {activity}")
    if style == "scenery_pov":
        if re.search(r"芒果汁|饮料|咖啡|\b(?:juice|coffee|drink)\b", idea, re.I):
            scene.append("Compose from table height with the drink in focus and the real surroundings softly visible.")
        elif re.search(r"店|\b(?:shop|bookstore|storefront)\b", idea, re.I):
            scene.append("Frame from eye level as if pausing briefly, with the shop and nearby street in the same view.")
    label = {"scenery_pov": "纯景物随手拍", "photo_2_5d": "2.5D 出镜", "anime_2d": "二次元出镜"}[style]
    return _make_brief(style, outfit, aspect, "\n".join(scene), f"{label} · {idea[:48]}", timestamp=ts)


_TRANSLATOR = """Plan one image for Wakaba Mutsumi's private chat or Moments.
The idea is the desired shot. Mood, activity and scene context only inform its atmosphere.
The application supplies identity, wardrobe, style, setting and lighting. Write only positive shot details.
For scenery_pov use include_character=false and describe only objects, textures, scenery and camera composition.
If Mutsumi or any part of her body or worn clothing is in frame, use include_character=true and photo_2_5d
(or anime_2d if specifically requested). Preserve the pose, expression and the exact focus of a close-up.
Obey scene_context/time_hint. In November through February twilight is 16:45–17:45 and night is 17:45–05:30.
Otherwise night is 18:30–05:00. Put all exclusions in negative_prompt only.
For photo_2_5d and anime_2d, NEVER put "anime", "cartoon", or "2D illustration" in negative_prompt.
Return one JSON object with include_character (boolean), style_mode (scenery_pov, photo_2_5d,
anime_2d), outfit (casual, school, guitar, none), aspect_ratio (3:4, 4:3, 1:1,
16:9), prompt (vivid English/bilingual shot details focusing on subject and framing),
negative_prompt, and summary (short Chinese shot description). Keep the idea's subject and avoid adding unrelated people."""


async def translate_idea(
    idea: str, *, style_hint: StyleHint = "auto", mood: str = "", activity: str = "",
    scene_context: str = "", models: ModelRegistry | None = None, now: datetime | None = None,
) -> ImageBrief:
    idea = idea.strip()
    if style_hint == "scenery_pov" and _frame_choice(idea) and (_BODY_OR_WORN.search(idea) or _IN_FRAME.search(idea)):
        style_hint = "photo_2_5d"
    ts, cleaned_context = _resolve_lighting_timestamp(idea, scene_context, now)
    context = {"mood": mood, "activity": activity, "scene_context": cleaned_context}
    if ts is not None:
        context["time_hint"] = ts.isoformat()
    fallback = _heuristic_brief(idea, style_hint=style_hint, mood=mood, activity=activity, scene_context=cleaned_context, now=now)
    if models is None:
        return fallback
    slot = "summarize"
    if hasattr(models, "is_available") and not models.is_available("summarize"):
        if not models.is_available("chat"):
            return fallback
        slot = "chat"
    messages = [
        {"role": "system", "content": _TRANSLATOR},
        {"role": "user", "content": json.dumps({"idea": idea, "style_hint": style_hint, **context}, ensure_ascii=False)},
    ]
    try:
        with thinking_profile("short"):
            async with asyncio.timeout(35):
                result = await models.chat(slot, messages, json_mode=True, timeout=35.0)
        raw = json.loads(result.text)
        prompt = raw["prompt"].strip()
        style = raw["style_mode"]
        includes = raw["include_character"]
        if not prompt or style not in _STYLE or includes is not (style != "scenery_pov"):
            return fallback
        expected_frame = _frame_choice(idea)
        character_style = "anime_2d" if _ANIME.search(idea) else "photo_2_5d"
        if style_hint != "auto" and style != style_hint:
            return fallback
        if style_hint == "auto" and (
            (expected_frame is not None and includes != expected_frame) or (includes and style != character_style)
        ):
            return fallback
        if ts and ((_is_night_hour(ts) and _DAYTIME_IDEA.search(prompt))
                   or (not _is_night_hour(ts) and _NIGHTTIME_IDEA.search(prompt))):
            return fallback
        if _NEGATIVE_TEXT.search(prompt) or _FRAME_EXCLUSIONS.search(prompt):
            return fallback
        if not includes and (
            _SCENERY_FIGURE.search(prompt)
            or _CHARACTER_NAME.search(prompt)
            or _BODY_OR_WORN.search(prompt)
            or (_IN_FRAME.search(prompt) and not _NO_CHARACTER.search(prompt))
        ):
            return fallback
        outfit = _normalize_outfit(str(raw.get("outfit") or ""))
        if not includes:
            outfit = "none"
        elif fallback.outfit in {"school", "guitar"}:
            outfit = fallback.outfit
        elif outfit not in OUTFIT_REFS:
            outfit = _outfit(f"{idea} {activity} {scene_context}")
        aspect = raw.get("aspect_ratio")
        if aspect not in PIXEL_SIZES["1k"]:
            aspect = fallback.aspect_ratio
        summary = raw.get("summary") or fallback.summary
        negative = raw.get("negative_prompt") or ""
        scene = prompt[:5000]
        if cleaned_context and (_ISO_STAMP.search(cleaned_context) or includes or _frame_choice(cleaned_context) is not True):
            scene += f"\nSetting: {cleaned_context}"
        return _make_brief(style, outfit, aspect, scene, summary[:100], negative[:800], timestamp=ts)
    except Exception:
        return fallback


_MAX_OUTPUT_BYTES = 24 * 1024 * 1024


class _GenerationError(ValueError):
    """Messages safe to include in the Studio and its ledger."""


def _decode_image(value: str, *, limit: int = _MAX_OUTPUT_BYTES) -> bytes:
    if value.startswith("data:image/"):
        value = value.partition(",")[2]
    if not value or len(value) > 4 * ((limit + 2) // 3):
        raise _GenerationError("服务商返回的图片大小无效")
    try:
        data = base64.b64decode(value, validate=True)
    except ValueError as exc:
        raise _GenerationError("服务商返回的图片 Base64 无效") from exc
    if len(data) > limit:
        raise _GenerationError("服务商返回的图片过大")
    return data


async def _public_image_address(url: httpx.URL) -> str:
    if url.scheme != "https" or not url.host or url.userinfo or url.port not in (None, 443):
        raise _GenerationError("服务商返回了不安全的图片下载地址")
    loop = asyncio.get_running_loop()
    addresses = await loop.getaddrinfo(url.raw_host.decode(), url.port or 443, type=socket.SOCK_STREAM)
    parsed = [ipaddress.ip_address(item[4][0]) for item in addresses]
    if not parsed or any(not address.is_global or address.is_multicast for address in parsed):
        raise _GenerationError("服务商返回了非公网图片下载地址")
    return str(parsed[0])


async def _download_image(
    client: httpx.AsyncClient, value: str,
) -> bytes:
    url = httpx.URL(value)
    for _ in range(4):
        address = await _public_image_address(url)
        # Connect to the validated address while keeping the original Host and TLS identity.
        async with client.stream(
            "GET", url.copy_with(host=address),
            headers={"Host": url.raw_host.decode(), "Connection": "close"},
            extensions={"sni_hostname": url.raw_host.decode()},
        ) as response:
            if response.is_redirect and "location" in response.headers:
                url = url.join(response.headers["location"])
                continue
            response.raise_for_status()
            result = bytearray()
            async for chunk in response.aiter_bytes():
                result.extend(chunk)
                if len(result) > _MAX_OUTPUT_BYTES:
                    raise _GenerationError("服务商返回的图片过大")
            return bytes(result)
    raise _GenerationError("图片下载重定向次数过多")


async def _image_result(client: httpx.AsyncClient, items: list[dict]) -> bytes:
    for item in items:
        encoded = item.get("b64_json") or item.get("base64") or item.get("image_base64")
        location = item.get("url") or item.get("image")
        if isinstance(location, dict):
            encoded = encoded or location.get("b64_json") or location.get("base64")
            location = location.get("url")
        if isinstance(encoded, str) and encoded:
            return _decode_image(encoded)
        if isinstance(location, str) and location:
            if location.startswith("data:image/"):
                return _decode_image(location)
            return await _download_image(client, location)
    raise _GenerationError("服务商未返回图片")


_SECRET_SNIPPET = re.compile(r"sk-[A-Za-z0-9._-]{8,}")


def _provider_error_detail(response: httpx.Response) -> str:
    try:
        payload = response.json()
    except ValueError:
        return ""
    if not isinstance(payload, dict):
        return ""
    err = payload.get("error") if isinstance(payload.get("error"), dict) else {}
    base_resp = payload.get("base_resp") if isinstance(payload.get("base_resp"), dict) else {}
    code = str(payload.get("code") or err.get("code") or base_resp.get("status_code") or "").strip()
    message = str(payload.get("message") or err.get("message") or base_resp.get("status_msg") or "").strip()
    parts = [p for p in (code, message) if p]
    if not parts:
        return ""
    detail = " · ".join(parts)
    detail = _SECRET_SNIPPET.sub("[redacted]", detail)
    return detail[:140]


def _image_json(response: httpx.Response) -> dict:
    response.raise_for_status()
    payload = response.json()
    if payload.get("error") or (payload.get("base_resp") or {}).get("status_code"):
        detail = _provider_error_detail(response)
        suffix = f"（{detail}）" if detail else ""
        raise _GenerationError(f"服务商拒绝了生图请求，请检查模型、密钥和参数{suffix}")
    return payload


@dataclass(frozen=True)
class _ImageRequest:
    provider: str
    base: str
    model: str
    key: str
    resolution: str
    unit_price: float
    brief: ImageBrief
    prompt: str
    references: list[str]

    @property
    def headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.key}"}

    @property
    def size(self) -> str:
        return PIXEL_SIZES[self.resolution][self.brief.aspect_ratio]

    @property
    def seedream_45(self) -> bool:
        return self.provider == "openai_compat" and "seedream-4-5" in self.model.lower()


async def _call_minimax(client: httpx.AsyncClient, request: _ImageRequest) -> bytes:
    h3 = request.model.lower().startswith("minimax-h3-image")
    body = {
        "model": request.model, "prompt": request.prompt, "aspect_ratio": request.brief.aspect_ratio,
        "n": 1, "response_format": "base64", "prompt_optimizer": False,
    }
    if h3:
        body["size"] = request.size
    if request.references:
        body["subject_reference"] = [
            {"type": "character", "image_file": ref} for ref in request.references
        ]
    response = await client.post(f"{request.base}/image_generation", json=body, headers=request.headers)
    if h3 and response.status_code in (404, 405):
        # H3's published API also exposes distinct OpenAI-style generation and edit endpoints.
        body = {"model": request.model, "prompt": request.prompt, "size": request.size,
                "n": 1, "response_format": "b64_json"}
        endpoint = "generations"
        if request.references:
            endpoint = "edits"
            body["images"] = [{"image_url": ref} for ref in request.references]
        response = await client.post(f"{request.base}/images/{endpoint}", json=body, headers=request.headers)
    items = _image_json(response).get("data") or []
    if isinstance(items, dict):
        items = [
            *({"b64_json": value} for value in items.get("image_base64") or []),
            *({"url": value} for value in items.get("image_urls") or []),
        ]
    return await _image_result(client, items)


async def _call_openai_compat(client: httpx.AsyncClient, request: _ImageRequest) -> bytes:
    size = request.size
    if request.seedream_45:
        # Seedream 4.5 requires at least 3,686,400 pixels. Smaller output is resized locally.
        size = {"3:4": "1728x2304", "4:3": "2304x1728", "1:1": "2048x2048", "16:9": "2560x1440"}[
            request.brief.aspect_ratio
        ]
    if "compatible-mode" in request.base and request.provider == "qwen":
        size = size.replace("x", "*")
    body = {"model": request.model, "prompt": request.prompt, "size": size, "n": 1, "response_format": "b64_json"}
    if request.references:
        body["image"] = request.references
    if request.seedream_45:
        body.update(watermark=False, sequential_image_generation="disabled")
    response = await client.post(f"{request.base}/images/generations", json=body, headers=request.headers)
    return await _image_result(client, _image_json(response).get("data") or [])


async def _call_qwen(client: httpx.AsyncClient, request: _ImageRequest) -> bytes:
    if request.key.startswith("sk-sp-") and httpx.URL(request.base).host == "dashscope.aliyuncs.com":
        raise _GenerationError(
            "检测到 sk-sp- 开头的千问 Token Plan 密钥，请将接口地址改为 "
            "https://token-plan.maas.qianwenaiapi.com/api/v1（模型填 qwen-image-3.0-pro 或 wan2.7-image-pro）"
        )
    if "compatible-mode" in request.base:
        return await _call_openai_compat(client, request)
    content = [{"image": ref} for ref in request.references] + [{"text": request.prompt}]
    response = await client.post(
        f"{request.base}/services/aigc/multimodal-generation/generation",
        headers=request.headers,
        json={
            "model": request.model,
            "input": {"messages": [{"role": "user", "content": content}]},
            "parameters": {"size": request.size.replace("x", "*"), "n": 1, "watermark": False,
                           "prompt_extend": False, "negative_prompt": request.brief.negative_prompt},
        },
    )
    payload = _image_json(response)
    if payload.get("code"):
        detail = _provider_error_detail(response)
        suffix = f"（{detail}）" if detail else ""
        raise _GenerationError(f"百炼拒绝了生图请求，请检查模型、密钥和参数{suffix}")
    output = payload.get("output") or {}
    items = [
        part for choice in output.get("choices") or []
        for part in choice.get("message", {}).get("content", [])
    ]
    return await _image_result(client, items + (output.get("results") or []) + (payload.get("data") or []))


async def _call_gemini(client: httpx.AsyncClient, request: _ImageRequest) -> bytes:
    parts = [
        {"inline_data": {"mime_type": "image/jpeg", "data": ref.partition(",")[2]}}
        for ref in request.references
    ]
    parts.append({"text": request.prompt})
    image_config = {"aspectRatio": request.brief.aspect_ratio}
    if not request.model.startswith("gemini-2.5-flash-image"):
        image_config["imageSize"] = request.resolution.upper()
    body = {
        "contents": [{"role": "user", "parts": parts}],
        "generationConfig": {"responseModalities": ["IMAGE"], "imageConfig": image_config},
    }
    response = await client.post(
        f"{request.base}/models/{quote(request.model, safe='')}:generateContent", params={"key": request.key}, json=body,
    )
    if response.status_code == 404 and request.model == "gemini-2.5-flash-image-preview":
        response = await client.post(
            f"{request.base}/models/gemini-2.5-flash-image:generateContent", params={"key": request.key}, json=body,
        )
    images = [
        {"b64_json": inline.get("data")}
        for candidate in _image_json(response).get("candidates") or []
        for part in candidate.get("content", {}).get("parts", [])
        if (inline := part.get("inlineData") or part.get("inline_data"))
        and (inline.get("mimeType") or inline.get("mime_type") or "").startswith("image/")
    ]
    return await _image_result(client, images)


_PROVIDERS = {
    "minimax": _call_minimax, "qwen": _call_qwen, "openai_compat": _call_openai_compat, "gemini": _call_gemini,
}


def _reference_data(data_dir: Path, refs: list[dict]) -> list[str]:
    images = []
    for ref in refs:
        path = reference_path(data_dir, ref["name"])
        if path is None:
            raise _GenerationError(f"参考图已移除：{ref['name']}")
        with Image.open(path, formats=["JPEG"]) as image:
            image = ImageOps.exif_transpose(image).convert("RGB")
            image.thumbnail((1600, 1600), Image.Resampling.LANCZOS)
            output = BytesIO()
            image.save(output, "JPEG", quality=90)
        images.append("data:image/jpeg;base64," + base64.b64encode(output.getvalue()).decode("ascii"))
    return images


def _prepare_picture(raw: bytes, request: _ImageRequest) -> str:
    formats = ["JPEG", "PNG", "WEBP", "GIF"]
    with Image.open(BytesIO(raw), formats=formats) as image:
        image.verify()
    with Image.open(BytesIO(raw), formats=formats) as image:
        image.load()
        resize = request.seedream_45 and request.resolution == "1k"
        if resize or len(raw) > 1024 * 1024:
            image = ImageOps.exif_transpose(image)
            if resize:
                image.thumbnail(tuple(map(int, request.size.split("x"))), Image.Resampling.LANCZOS)
            output = BytesIO()
            image.save(output, "WEBP", quality=90)
            if resize or output.tell() < len(raw):
                raw = output.getvalue()
    if len(raw) > MAX_IMAGE_BYTES:
        raise _GenerationError("压缩后的图片超过 8 MiB")
    return base64.b64encode(raw).decode("ascii")


_LEDGER = """
CREATE TABLE IF NOT EXISTS generated_images (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    world_id TEXT NOT NULL,
    at REAL NOT NULL,
    source TEXT NOT NULL,
    idea TEXT NOT NULL,
    style_mode TEXT NOT NULL,
    include_character INTEGER NOT NULL,
    outfit TEXT NOT NULL DEFAULT '',
    prompt TEXT NOT NULL,
    provider TEXT NOT NULL,
    model TEXT NOT NULL,
    picture_key TEXT NOT NULL DEFAULT '',
    estimated_cost_cny REAL NOT NULL DEFAULT 0.0,
    status TEXT NOT NULL,
    error TEXT NOT NULL DEFAULT '',
    elapsed_ms INTEGER NOT NULL DEFAULT 0
)
"""


def _event_references_picture(conn: sqlite3.Connection, key: str) -> bool:
    columns = {column[1] for column in conn.execute("PRAGMA table_info(events)")}
    if not columns:
        return False
    searchable = sorted(columns & {"body", "picture_key", "picture", "original"})
    if not searchable:
        return True
    conditions = " OR ".join(f"instr({name}, ?) > 0" for name in searchable)
    return conn.execute(f"SELECT 1 FROM events WHERE {conditions} LIMIT 1", [key] * len(searchable)).fetchone() is not None


class ImageGenService:
    def __init__(
        self, db: Database, settings: Settings, models: ModelRegistry | None, clock: Clock, *,
        world_id: str, transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.db = db
        self.settings = settings
        self.models = models
        self.clock = clock
        self.world_id = world_id
        self._transport = transport
        self._generation_lock = asyncio.Lock()

    def _ensure_ledger(self) -> None:
        self.db.execute(_LEDGER)
        self.db.execute("""
            CREATE INDEX IF NOT EXISTS generated_images_by_day ON generated_images(world_id, at)
        """)
        # Removing gallery history must not reset today's count or estimated spend.
        self.db.execute("""
            CREATE TABLE IF NOT EXISTS deleted_generated_image_usage (
                world_id TEXT NOT NULL, at REAL NOT NULL, estimated_cost_cny REAL NOT NULL
            )
        """)

    def usage_today(self, now: datetime | None = None) -> dict:
        self._ensure_ledger()
        start = self.clock.start_of_day(now)
        begin, end = start.timestamp(), (start + timedelta(days=1)).timestamp()
        row = self.db.query_one("""
            SELECT count(*) AS count, coalesce(sum(estimated_cost_cny), 0) AS cost FROM (
                SELECT estimated_cost_cny FROM generated_images
                WHERE world_id = ? AND at >= ? AND at < ? AND status = 'ok'
                UNION ALL
                SELECT estimated_cost_cny FROM deleted_generated_image_usage
                WHERE world_id = ? AND at >= ? AND at < ?
            )
        """, (self.world_id, begin, end, self.world_id, begin, end))
        count, cost = row["count"], round(row["cost"], 8)
        settings = self.settings
        daily_max = settings.image_gen_daily_max
        budget = settings.image_gen_daily_budget_cny
        reason = ""
        exhausted = False
        if not settings.image_gen_enabled:
            reason = "自动生图已关闭"
        elif not settings.image_gen_api_key.strip():
            reason = "请先配置生图 API Key"
        elif count >= daily_max:
            exhausted = True
            reason = "已达到每日生图张数上限"
        elif budget > 0 and (cost >= budget or round(cost + settings.image_gen_unit_price_cny, 8) > budget):
            exhausted = True
            reason = "下一张图将超出每日生图估算预算，或预算已用完"
        return {
            "countToday": count, "dailyMax": daily_max, "remainingToday": max(0, daily_max - count),
            "estimatedCostTodayCny": cost, "dailyBudgetCny": budget, "canAutoGenerate": not reason,
            "blockReason": reason, "budgetExhausted": exhausted,
        }

    def recent_records(self, limit: int = 24) -> list[dict]:
        self._ensure_ledger()
        rows = self.db.query(
            "SELECT * FROM generated_images WHERE world_id = ? ORDER BY id DESC LIMIT ?",
            (self.world_id, max(1, min(limit, 100))),
        )
        return [{**dict(row), "include_character": bool(row["include_character"])} for row in rows]

    async def preview(
        self, idea: str, *, style_hint: StyleHint = "auto", mood: str = "", activity: str = "", scene_context: str = "",
        now: datetime | None = None, source: str = "manual",
    ) -> tuple[ImageBrief, list[dict]]:
        style = self.settings.image_gen_default_style if style_hint == "auto" else style_hint
        effective_now = now or self.clock.now()
        if source in {"chat_photo", "moments"}:
            frame = _frame_choice(idea)
            if frame is True:
                style = "photo_2_5d"
            elif frame is False and style_hint == "auto":
                style = "scenery_pov"
        if source in {"chat_photo", "scene"}:
            # The chat tool already supplied composition. A second model must not rewrite the live facts.
            brief = _heuristic_brief(
                idea, style_hint=style, mood=mood, activity=activity, scene_context=scene_context,
                now=effective_now, outfit_hint=_outfit(f"{idea} {activity} {scene_context}") if source == "chat_photo" else _outfit(f"{activity} {scene_context}"),
            )
        else:
            brief = await translate_idea(
                idea, style_hint=style, mood=mood, activity=activity, scene_context=scene_context,
                models=self.models, now=effective_now,
            )
        refs = []
        if self.settings.image_gen_use_references or brief.style_mode == "photo_2_5d":
            refs = select_references(
                self.settings.data_dir, style_mode=brief.style_mode, include_character=brief.include_character,
                outfit=brief.outfit, scene_hint=f"{idea} {activity} {scene_context}",
            )
        return brief, refs

    async def generate(
        self, idea: str, *, source: str = "manual", style_hint: StyleHint = "auto", mood: str = "", activity: str = "",
        scene_context: str = "", force: bool = False, prompt_override: str = "", preflight=None,
    ) -> dict:
        result: dict[str, Any] = {
            "ok": False, "id": None, "picture_key": "", "brief": None, "references_used": [],
            "estimated_cost_cny": 0.0, "usage": None, "error": "", "elapsed_ms": 0,
        }
        idea = idea.strip()
        automatic = source not in {"manual", "testbench"} and not force
        async with self._generation_lock:
            if preflight and not preflight():
                return {**result, "error": "原消息已失效或已取消"}
            began = perf_counter()
            result["usage"] = usage = self.usage_today()
            if not idea:
                return {**result, "error": "请输入想画的内容"}
            if not self.settings.image_gen_api_key.strip():
                return {**result, "error": "请先配置生图 API Key"}
            if automatic and not usage["canAutoGenerate"]:
                return {**result, "error": usage["blockReason"]}
            if source == "moments" and "发生时间" in scene_context:
                scene_context = f"追忆补发，原拍摄地点 {scene_context}"
            brief, refs = await self.preview(
                idea, style_hint=style_hint, mood=mood, activity=activity, scene_context=scene_context, now=self.clock.now(), source=source,
            )
            override = prompt_override.strip()
            if override:
                if not brief.include_character and _frame_choice(override) is True:
                    return {**result, "error": "纯景物提示词要求不出镜，请删去人物镜头或选择出镜风格"}
                ts = _extract_timestamp(scene_context, self.clock.now())
                brief = _make_brief(brief.style_mode, brief.outfit, brief.aspect_ratio, override, brief.summary, timestamp=ts)
            settings = self.settings
            now = self.clock.now()
            result["usage"] = usage = self.usage_today(now)
            if not settings.image_gen_api_key.strip():
                return {**result, "error": "请先配置生图 API Key"}
            if automatic and not usage["canAutoGenerate"]:
                return {**result, "error": usage["blockReason"]}

            prompt = brief.prompt
            if override and not automatic and settings.image_gen_provider == "minimax" and not brief.include_character:
                # MiniMax's manual composition editor has no separate negative field.
                prompt += " Keep the frame entirely free of people."
            model = ("qwen-image-3.0-pro" if source == "moments" and settings.image_gen_provider == "qwen"
                     else settings.image_gen_model.strip())
            request = _ImageRequest(
                settings.image_gen_provider, settings.image_gen_base_url.strip().rstrip("/"),
                model, settings.image_gen_api_key.strip(), settings.image_gen_resolution,
                settings.image_gen_unit_price_cny, brief, prompt, [],
            )
            result["brief"] = asdict(brief)
            result["prompt"] = prompt
            result.update(idea=idea, source=source, at=now.timestamp(), provider=request.provider, model=request.model)
            encoded = ""
            try:
                base = httpx.URL(request.base)
                if not base.host or base.scheme not in {"http", "https"} or base.userinfo or base.query or base.fragment:
                    raise _GenerationError("请填写有效的生图接口地址")
                if not request.model:
                    raise _GenerationError("请填写生图模型名")
                if brief.style_mode == "photo_2_5d" and (
                    len(refs) != 3 or refs[1]["name"] != OUTFIT_REFS[brief.outfit]
                ):
                    raise _GenerationError("出镜照片缺少正脸、对应衣着或 2.5D 风格参考图")
                request = replace(request, references=await asyncio.to_thread(_reference_data, settings.data_dir, refs))
                result["references_used"] = refs
                async with (
                    asyncio.timeout(120.0),
                    httpx.AsyncClient(timeout=httpx.Timeout(120.0, connect=15.0), transport=self._transport,
                                      trust_env=False) as client,
                ):
                    if preflight and not preflight():
                        return {**result, "error": "原消息已失效或已取消"}
                    raw = await _PROVIDERS[request.provider](client, request)
                encoded = await asyncio.to_thread(_prepare_picture, raw, request)
            except _GenerationError as exc:
                result["error"] = str(exc)
                log.warning("生图失败 provider=%s model=%s reason=%s", request.provider, request.model, exc)
            except httpx.HTTPStatusError as exc:
                detail = _provider_error_detail(exc.response)
                suffix = f"：{detail}" if detail else ""
                result["error"] = f"生图服务请求失败（HTTP {exc.response.status_code}{suffix}）"
                log.warning(
                    "生图 HTTP 错误 provider=%s model=%s status=%s detail=%s",
                    request.provider, request.model, exc.response.status_code, detail,
                )
            except (TimeoutError, httpx.TimeoutException):
                result["error"] = "生图服务请求超时"
                log.warning("生图超时 provider=%s model=%s", request.provider, request.model)
            except httpx.HTTPError as exc:
                result["error"] = f"连接生图服务失败（{type(exc).__name__}），请检查接口地址、网络及密钥是否与接口匹配"
                log.warning("生图网络错误 provider=%s model=%s err=%s", request.provider, request.model, type(exc).__name__)
            except (OSError, ValueError, TypeError, KeyError, AttributeError, Image.DecompressionBombError) as exc:
                result["error"] = "无法读取参考图或解析返回的图片"
                log.warning("生图数据处理失败 provider=%s model=%s err=%s", request.provider, request.model, type(exc).__name__)
            result["elapsed_ms"] = round((perf_counter() - began) * 1000)

            with self.db.write() as conn:
                if encoded:
                    try:
                        result["picture_key"] = store_picture(settings.data_dir, encoded)
                    except (OSError, ValueError):
                        result["error"] = "图片无法保存到伴侣图库"
                    else:
                        result["ok"] = True
                        result["estimated_cost_cny"] = request.unit_price
                result["status"] = "ok" if result["ok"] else "error"
                row = conn.execute("""
                    INSERT INTO generated_images
                    (world_id, at, source, idea, style_mode, include_character, outfit, prompt, provider, model,
                     picture_key, estimated_cost_cny, status, error, elapsed_ms)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, (
                    self.world_id, now.timestamp(), source, idea, brief.style_mode, brief.include_character, brief.outfit,
                    prompt, request.provider, request.model, result["picture_key"], result["estimated_cost_cny"],
                    result["status"], result["error"], result["elapsed_ms"],
                ))
                result["id"] = row.lastrowid
            result["usage"] = self.usage_today()
            return result

    def delete_record(self, record_id: int) -> bool:
        self._ensure_ledger()
        data_dir = self.settings.data_dir
        control = data_dir / "client-pair" / "control.db"
        # The sync events are stored separately from the memory ledger.
        paired = (
            closing(sqlite3.connect(control.resolve().as_uri() + "?mode=rw", uri=True))
            if control.is_file() else nullcontext()
        )
        with paired as events:
            if events is not None:
                events.execute("BEGIN IMMEDIATE")
            return self._delete_record(record_id, data_dir, events)

    def _delete_record(self, record_id: int, data_dir: Path, events: sqlite3.Connection | None) -> bool:
        with self.db.write() as conn:
            row = conn.execute(
                "SELECT * FROM generated_images WHERE id = ? AND world_id = ?", (record_id, self.world_id),
            ).fetchone()
            if row is None:
                return False
            if row["status"] == "ok":
                conn.execute(
                    "INSERT INTO deleted_generated_image_usage VALUES (?, ?, ?)",
                    (self.world_id, row["at"], row["estimated_cost_cny"]),
                )
            conn.execute("DELETE FROM generated_images WHERE id = ?", (record_id,))
            key = row["picture_key"]
            if not key or conn.execute("SELECT 1 FROM generated_images WHERE picture_key = ? LIMIT 1", (key,)).fetchone():
                return True
            if conn.execute("SELECT 1 FROM sqlite_master WHERE name='moments_posts' AND type='table'").fetchone():
                in_moments = conn.execute(
                    """SELECT 1 FROM moments_posts, json_each(images_json)
                       WHERE deleted=0 AND json_each.value=? LIMIT 1""",
                    (key,),
                ).fetchone()
                if in_moments:
                    return True
            if conn.execute("SELECT 1 FROM messages WHERE json_valid(meta_json) "
                            "AND json_extract(meta_json,'$.picture')=? LIMIT 1", (key,)).fetchone():
                return True
            if not _event_references_picture(conn, key) and (events is None or not _event_references_picture(events, key)):
                path = picture_path(data_dir, key)
                if path.resolve() == data_dir.resolve() / "media" / "companion-pictures" / key:
                    path.unlink(missing_ok=True)
        return True
