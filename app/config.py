"""集中配置。所有可变量都从这里取，不在别处硬编码。

设计约束（对应 PLAN.md D2）：未来要把整个项目搬到服务器或另一台机器，
因此路径、端口、密钥、模型全部走环境变量；.env 不入版本库。
"""

from __future__ import annotations

import functools
import math
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import time
from pathlib import Path
from typing import Annotated, Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, Field, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

_LEGACY_VOICE = Path(__file__).resolve().parents[1] / "data" / "GPT-SoVITS"


def _voice_default(relative: str, fallback: str = "") -> str:
    path = _LEGACY_VOICE / relative
    return str(path) if path.exists() else fallback


LLMSlotName = Literal["chat", "vision", "summarize", "embedding"]


# ============================================================================
#  配置元数据
#
#  这份 schema 是「后台图形界面」的唯一事实来源：前端不写死任何字段，
#  拿到 schema 就自动渲染表单。以后加设置项只改这里，不用碰 JavaScript。
#
#  restart=True 表示这项改了必须重启进程才生效（比如监听端口）；其余全部热生效。
# ============================================================================


@dataclass(frozen=True)
class ConfigField:
    key: str
    label: str
    type: str = "text"  # text / password / number / float / bool / time / select / intlist
    hint: str = ""
    secret: bool = False
    restart: bool = False
    options: tuple[tuple[str, str], ...] = ()
    minimum: float | None = None
    maximum: float | None = None


@dataclass(frozen=True)
class ConfigSection:
    key: str
    title: str
    description: str
    fields: tuple[ConfigField, ...]


def _slot_fields(
    prefix: str, label: str, *, hint: str, key_hint: str = "", model_hint: str = ""
) -> tuple[ConfigField, ...]:
    base = f"llm_{prefix}_"
    fields = (
        ConfigField(f"{base}base_url", f"{label} · 接口地址", hint=hint),
        ConfigField(f"{base}api_key", f"{label} · API Key", type="password", secret=True, hint=key_hint),
        ConfigField(f"{base}model", f"{label} · 模型名", hint=model_hint),
        ConfigField(f"{base}temperature", f"{label} · 温度", type="float", minimum=0.0, maximum=2.0),
        ConfigField(f"{base}max_tokens", f"{label} · 最大输出", type="number", minimum=0, maximum=32000,
                    hint="正文生成额度；千问明确设置思考预算时，实际请求会额外预留思考空间。最终字数仍受人设与任务规则约束。"),
    )
    if prefix in {"chat", "summarize"}:
        fields += (
            ConfigField(f"{base}thinking_mode", f"{label} · 百炼千问思考模式", type="select",
                        options=(("default", "供应商默认"), ("on", "开启"), ("off", "关闭")),
                        hint="只在明确选择时发送思考参数；其他供应商保持默认。"),
            ConfigField(f"{base}thinking_budget", f"{label} · 思考 Token 上限", type="number", minimum=0,
                        hint="0 不设额外总上限；启用分任务预算时按任务选择，否则保持供应商默认。正数会限制各任务上限；不是回复字数。"),
        )
    return fields


CONFIG_SECTIONS: tuple[ConfigSection, ...] = (
    ConfigSection(
        key="models",
        title="模型与 API",
        description="四个槽位互相独立，可以指向完全不同的供应商——只要接口是 OpenAI 兼容的。",
        fields=(
            *_slot_fields(
                "chat",
                "角色扮演",
                hint="主对话模型。api_key 留空时机器人不会回复。",
                model_hint="模型名，例如 deepseek-reasoner；不要填接口地址。",
            ),
            ConfigField(
                "llm_chat_reasoning_effort",
                "角色模型 · 思考强度",
                type="text",
                hint="只用于支持 reasoning_effort 的模型。设置独立思考预算时优先使用预算；后台可查看实际发送参数。",
            ),
            *_slot_fields(
                "vision",
                "图片理解",
                hint="本项目当前识图流程先经这里理解图片，再将结果交给聊天模型。不配则保留图片占位符。",
                key_hint="留空则沿用「角色扮演」的 API Key（两个槽位是同一个供应商时）。",
            ),            *_slot_fields("summarize", "记忆归纳", hint="整理事实、主体、时间和状态，证据准确性优先。不配则不会自动归纳。"),
            ConfigField("llm_embedding_base_url", "向量化 · 接口地址"),
            ConfigField("llm_embedding_api_key", "向量化 · API Key", type="password", secret=True),
            ConfigField("llm_embedding_model", "向量化 · 模型名", hint="不配也能跑，但记忆召回质量会下降。"),
            ConfigField("document_study_enabled", "收到文本文档时自动精读", type="bool"),
            ConfigField("screenshot_study_enabled", "明确请求时精读截图", type="bool", hint="普通图片按原方式回应。最近几张来图暂存供回看；精读后的原图、网页依据和个人理解可在阅读与实践查阅。"),
            ConfigField("autonomy_curiosity_traces", "近期好奇与阅读短记", type="bool"),
            ConfigField("autonomy_activity_enabled", "自主安排眼前的空闲", type="bool",
                        hint="可自己安排当前地点的空闲时间，保留已约时段。关闭后不再新增私人日程，保留已有日程和兴趣。"),
            ConfigField("autonomy_continuity", "空闲时回想经历与延续兴趣", type="bool",
                        hint="按新经历独立整理感受，允许回读已保存的资料，按当前活动判断是否实践。可能增加模型调用。"),
            ConfigField("event_autonomy_enabled", "随经历自主决定阅读、动态和联系", type="bool"),
            ConfigField("autonomy_limits_enabled", "启用应急日上限（沿用三项原上限）", type="bool"),
            ConfigField("autonomy_album_enabled", "允许用已有配图预算留私人照片", type="bool"),
            ConfigField("autonomy_curiosity", "好奇心", type="number", minimum=1, maximum=5),
            ConfigField("autonomy_depth", "阅读深度", type="number", minimum=1, maximum=5),
            ConfigField("autonomy_share", "公开分享倾向", type="number", minimum=1, maximum=5),
            ConfigField("contact_life_enabled", "生活节点与饭前招呼", type="bool"),
            ConfigField("contact_gesture_enabled", "同室时允许安静的小动作", type="bool"),
            ConfigField("contact_wish_enabled", "暂留想说的事", type="bool"),
            ConfigField("contact_near", "同处主动程度（参考）", type="number", minimum=1, maximum=5),
            ConfigField("contact_remote", "线上主动程度（参考）", type="number", minimum=1, maximum=5),
            ConfigField("autonomy_care", "主动关心倾向", type="number", minimum=1, maximum=5),
            ConfigField("life_objects_enabled", "物品与场景连续性", type="bool", hint="记录已发生的位置和使用变化，离场后只保留最后见到的位置。关闭后保留记录。"),
            ConfigField("day_assistant_enabled", "对话事务助手", type="bool"),
            ConfigField("day_infer_enabled", "从明确计划自动记普通待办", type="bool"),
            ConfigField("initiative_enabled", "自然亲密与独立探索", type="bool",
                        hint="伴侣模式下，阅读、动态与联系分别判断。原定时会话改为浮动机会，仍可保持沉默。"),
            ConfigField("initiative_read_checks", "每日好奇心机会", type="number", minimum=0, maximum=16,
                        hint="长时间没阅读可增加两次机会。设为 0 只保留事件触发，实际阅读仍受每日上限控制。"),
            ConfigField("initiative_post_checks", "每日动态选材机会", type="number", minimum=0, maximum=10,
                        hint="只决定何时翻看生活素材。设为 0 只保留事件触发。"),
            ConfigField("schedule_reading_enabled", "日程中自主查资料", type="bool",
                        hint="允许睦从当前活动和好奇心出发读网页，并在合适时尝试。"),
            ConfigField("schedule_reading_cooldown_hours", "忙碌时自主阅读冷却（小时，0=无下限）", type="number",
                        minimum=0, maximum=168,
                        hint="忙碌时按此值冷却。空闲和休息时段仅保留 15 分钟防抖，仍受每日上限约束。"),
            ConfigField("schedule_reading_daily_max", "每日主动阅读上限", type="number",
                        minimum=0, maximum=10, hint="设为 0 时暂停自动阅读。"),
            ConfigField("life_autonomous_outcomes", "生活经历由自主活动产生", type="bool",
                        hint="开启后日程只提供背景，不把模板预设心情与结果当成已发生的事实。关闭后沿用模板结算。与回忆方式独立。"),
            ConfigField("practice_reflection_enabled", "尝试后回顾实际体验", type="bool",
                        hint="仅对新结束、没有可靠结果的模拟实践调用模型。可以没有进展、失败或停下。"),
            ConfigField("interest_views_enabled", "从实践调整个人做法", type="bool",
                        hint="新结束的模拟实践与兴趣明确关联后，可额外调用一次模型。关闭后暂停回顾与采用，保留历程。"),
            ConfigField("schedule_free_moment_enabled", "自由时段自主小事记录", type="bool"),
            ConfigField("web_research_model", "联网搜索与网页阅读模型",
                        hint="使用已有百炼连接和密钥。默认 qwen3.7-plus，也可填写百炼支持网页抓取的 DeepSeek 模型。"),
            ConfigField('companion_enabled', '伴侣自主回忆与生活', type='bool',
                        hint='使用已有记忆和生活能力，角色知识与表达受现有人设约束。'),
            ConfigField('dual_pass_mode', '对话导演', type='select',
                        options=(('active', '双阶段'), ('shadow', '影子观察'), ('off', '关闭')),
                        hint='影子模式只记录判断，异常自动回到原对话。'),
            ConfigField('misunderstanding_enabled', '误会与澄清', type='bool',
                        hint='双阶段对话可留下暂时的疑虑。可能澄清时额外核对一次原话。关闭后停止新增与核对，已澄清的解释仍用于纠偏。'),
            ConfigField('dialog_choice_enabled', '邀约与手头安排', type='bool',
                        hint='双阶段对话时，导演结合手头活动和已约时间做选择。不会额外调用模型或直接改期。关闭后沿用原有判断。'),
            ConfigField('llm_director_model', '导演模型', hint='沿用聊天服务和密钥，留空沿用聊天模型。'),
            ConfigField('llm_director_escalation_model', '导演复核模型', hint='低置信或高风险时复核一次，留空仅提高回复思考预算。'),
            ConfigField('llm_companion_chat_model', '陪伴模式回复模型',
                        hint='开启实时陪伴（一起看视频/玩游戏）或游戏模式时自动切换的前端回复模型；留空沿用日常聊天模型。'),
            ConfigField('dual_pass_timeout_seconds', '导演总时限（秒）', type='float', minimum=0.1, maximum=120,
                        hint='包含复核时间，超时继续普通对话。'),
            ConfigField('companion_quality', '伴侣思考空间', type='select',
                        options=(('provider', '跟随模型充分思考'), ('custom', '沿用自定义额度')),
                        hint='充分思考会增加等待与费用，短台词规则独立生效。'),
            ConfigField('adaptive_thinking_enabled' , '按任务分配思考预算', type='bool',
                        hint='仅用于已明确开启思考的千问；普通聊天较快，复杂对话允许更长思考。不会切换模型。'),
            ConfigField('thinking_ordinary_tokens', '普通聊天 · 思考上限', type='number', minimum=1024, maximum=32768),
            ConfigField('thinking_complex_tokens', '复杂对话 · 思考上限', type='number', minimum=1024, maximum=32768),
            ConfigField('thinking_background_tokens', '后台归纳 · 思考上限', type='number', minimum=1024, maximum=32768),
            ConfigField('background_output_tokens', '摘要与复盘 · 最大输出', type='number', minimum=1024, maximum=16000,
                        hint='容纳结构化证据，减少归纳被截断；不改变聊天回复字数。'),
        ),
    ),
    ConfigSection(
        key="image_gen",
        title="图像生成",
        description="为动态和聊天分享生成图片，可在生图工坊试画。",
        fields=(
            ConfigField("image_gen_enabled", "启用自动生图", type="bool"),
            ConfigField("chat_photo_enabled", "允许对话拍照（线上与同处）", type="bool"),
            ConfigField("image_gen_provider", "服务商", type="select",
                        options=(("minimax", "MiniMax"), ("qwen", "阿里云百炼"),
                                 ("openai_compat", "Seedream / OpenAI 兼容"), ("gemini", "Gemini"))),
            ConfigField("image_gen_base_url", "接口地址"),
            ConfigField("image_gen_api_key", "API Key", type="password", secret=True),
            ConfigField("image_gen_model", "模型名"),
            ConfigField("image_gen_resolution", "分辨率", type="select", options=(("1k", "1K"), ("2k", "2K"))),
            ConfigField("image_gen_default_style", "默认风格策略", type="select",
                        options=(("auto", "自动判断"), ("scenery_pov", "纯景物随手拍"),
                                 ("photo_2_5d", "2.5D 仿现实"), ("anime_2d", "纯二次元"))),
            ConfigField("image_gen_daily_max", "每日自动生图上限", type="number", minimum=0, maximum=20,
                        hint="每日自动生图上限（发动态/主动分享），默认 6 张，预算为 0 时只限制张数"),
            ConfigField("image_gen_unit_price_cny", "单张估算单价（元）", type="float", minimum=0, maximum=10,
                        hint="用于后台估算今日花费（MiniMax-H3-Image 2K 约 0.12~0.18 元/张）"),
            ConfigField("image_gen_daily_budget_cny", "每日预算上限（元）", type="float", minimum=0, maximum=50,
                        hint="每日自动生图估算预算上限（元），0 表示不限"),
            ConfigField("image_gen_use_references", "出镜时附带参考图", type="bool",
                        hint="小睦出镜时自动附带角色与服装参考图，保证不崩脸；纯景物随手拍不会带人物参考图"),
        ),
    ),
    ConfigSection(
        key="moments",
        title="空间动态",
        description="安排小睦发动态、配图和回复的节奏。",
        fields=(
            ConfigField("moments_enabled", "启用空间动态", type="bool"),
            ConfigField("moments_caption_review", "多句动态发布前校对", type="bool",
                        hint="对她的多句正文额外调用一次模型，按原素材删去无关或缺乏依据的句子。"),
            ConfigField("moments_caption_style", "动态正文措辞偏好", hint="仅影响小睦的新动态，留空使用默认文风。最多 240 字。"),
            ConfigField("moments_daily_max", "每日发动态上限", type="number", minimum=0, maximum=8),
            ConfigField("moments_cooldown_hours", "动态发布软冷却下限（小时，0=无下限）", type="number",
                        minimum=0, maximum=48,
                        hint="只提供防刷屏下限。LLM 统一权衡是否发动态、阅读或跳过，课中软克制；配图优先选已发生的生活瞬间。"),
            ConfigField("moments_auto_image", "自动配图", type="bool",
                        hint="发动态时自动配图：读书感悟生成网页快照卡片，生活动态在生图预算内自动调用生图工坊"),
            ConfigField("moments_comment_delay_min_sec", "最短回复延迟（秒）", type="number", minimum=0, maximum=300,
                        hint="你发动态或评论后，小睦过来回复的最短等待秒数"),
            ConfigField("moments_comment_delay_max_sec", "最长回复延迟（秒）", type="number", minimum=0, maximum=600,
                        hint="你发动态或评论后，小睦过来回复的最长等待秒数"),
        ),
    ),
    ConfigSection(
        key="qq",
        title="消息渠道与配对",
        description="机器人连 NapCat 的方式。改完需要重启进程。",
        fields=(
            ConfigField("qq_channel_enabled","QQ 收发",type="bool",hint="关闭后 QQ 停收、停发、暂停补发。开启并连接后将补发明确未送出的文字。"),
            ConfigField("client_channel_enabled","伴侣窗口与手机收发",type="bool",hint="在线消息由电脑的同一条回复管线生成。"),
            ConfigField("client_link_enabled","运行手机配对服务",type="bool",restart=True),
            ConfigField("client_link_port","手机配对端口",type="number",minimum=1024,maximum=65535,restart=True),
            ConfigField("handoff_timeout_seconds", "交接握手超时（秒）", type="number", minimum=10, maximum=600, restart=True),
            ConfigField("cloud_brain_mode", "云端大脑模式", type="bool", restart=True),
            ConfigField("remote_tts_enabled", "启用远程语音合成", type="bool"),
            ConfigField("remote_tts_timeout_seconds", "远程语音合成超时（秒）", type="number", minimum=3, maximum=180,
                        hint="按需冷启动本地 GPT-SoVITS 约需 45–60 秒，建议保留 90 秒以上；热态通常 3–5 秒返回。"),
            ConfigField(
                "onebot_mode",
                "连接方式",
                type="select",
                restart=True,
                options=(("reverse", "反向（推荐：NapCat 连过来）"), ("forward", "正向（机器人连过去）")),
            ),
            ConfigField("onebot_reverse_path", "反向 WS 路径", restart=True,
                        hint="NapCat 那边填 ws://127.0.0.1:<端口号> + 这个路径"),
            ConfigField("onebot_reverse_token", "反向 WS Token", type="password", secret=True, restart=True),
            ConfigField("onebot_ws_url", "NapCat 地址（正向模式用）", restart=True),
            ConfigField("onebot_access_token", "NapCat Token（正向模式用）", type="password", secret=True, restart=True),
            ConfigField("allowed_users", "你的 QQ 号", type="intlist", restart=True,
                        hint="只填本人的一个 QQ 号；更换后重启以载入对应历史。"),
            ConfigField("self_id", "机器人自己的 QQ 号", type="number", minimum=0,
                        hint="留空会自动从事件里学习。"),
            ConfigField("napcat_path", "NapCat 安装目录",
                        hint="在「QQ 连接」页里填或自动探测。填了才能一键启动。"),
            ConfigField(
                "napcat_autostart",
                "随 bot 自动启动 NapCat",
                type="bool",
                hint="打开后 bot 启动约 8 秒会尝试拉起 NapCat；已在运行则跳过。",
            ),
            ConfigField("napcat_webui_url", "NapCat WebUI 地址",
                        hint="扫码登录和网络配置都在那个界面里。默认 6099 端口。"),
        ),
    ),
    ConfigSection(
        key="persona",
        title="角色与拟人化",
        description="影响她说话的样子。改完立即生效。",
        fields=(
            ConfigField("bot_nickname", "角色名"),
            ConfigField(
                "persona_engine",
                "人设引擎",
                type="select",
                options=(("legacy", "旧版完整人设（稳定）"), ("compiled", "编译版短人设（实验）")),
                hint="默认旧版；编译版使用短核心 + 行为策略 + 单张风格卡，适合低预算，先小范围试验。",
            ),
            ConfigField(
                "mortis_enabled",
                "启用 Mortis（舞台面具）",
                type="bool",
                hint="默认关闭。关闭时她始终是纯粹的若叶睦——面具设定不会被注入，也不会被触发。",
            ),
            ConfigField("companion_memory_mode", "伴侣回忆方式", type="select",
                        hint="自然联想按日期和具体线索带入一段印象及相关片段。沿同一事件追问可展开细节，明确要求核对时查看原记录。",
                        options=(("legacy", "原有召回"), ("ondemand", "按需查阅"), ("hybrid", "按需查阅与自然联想"))),
            ConfigField("history_turns", "回传上下文条数", type="number", minimum=2, maximum=80),
            ConfigField("recall_budget_tokens", "单次召回正文预算（估算 token）", type="number", minimum=200, maximum=8000, hint="候选检索与历史印象按此预算控制。主动联系最多 2400，游戏观察最多 900。固定记忆、画像、原文和工具额外开销另计。"),
            ConfigField("summary_review_mode", "新增摘要独立核验", type="select",
                        options=(("off", "关闭"), ("suggest", "只给建议"), ("auto", "证据通过后自动更正")),
                        hint="每个新增对话包最多三次额外模型请求。查看依据与撤销请到记忆索引。"),
            ConfigField("summary_review_model", "独立核验模型", hint="使用聊天接口。须与归纳模型不同，留空时只记录待核。"),
            ConfigField("summary_review_max_tokens", "核验单次生成上限", type="number", minimum=1024, maximum=32768),
            ConfigField("summary_review_timeout", "核验单次时限（秒）", type="number", minimum=15, maximum=180),
            ConfigField("summary_review_expert", "争议复核模型", hint="复用聊天接口，留空停用。须与归纳、核验模型不同。"),
            ConfigField("summary_review_expert_tokens", "复核单次生成上限", type="number", minimum=1024, maximum=32768),
            ConfigField("summary_review_thinking", "核验思考模式", type="select",
                        options=(("provider", "模型默认"), ("on", "开启"), ("off", "关闭"))),
            ConfigField("summary_review_trigger", "复核条件", type="select",
                        options=(("dispute", "存疑与改口"), ("important", "另含重要及复杂内容"), ("all", "全部核验"))),
            ConfigField("summary_review_topics", "长对话按话题分包", type="bool",
                        hint="自动核验时，至少 12 条的对话可在明确换题处拆成两包。存疑时保持原样。"),
            ConfigField("summary_review_later", "跨包明确更正", type="bool", hint="仅附加有原话证据的更正，不覆盖历史原文。"),
            ConfigField("memory_care_continuation", "有新进展时延续挂念", type="bool", hint="已关心过的话题有新困扰时才可再次进入候选。"),
            ConfigField("portrait_context_mode", "自动印象与长期摘要的使用", type="select",
                        options=(("related", "按话题选取"), ("asked", "仅在问印象时"), ("off", "不带入")),
                        hint="角色状态页可预览。只控制自动背景，不影响手工固定资料和常规记忆检索。"),
            ConfigField("system_summary_enabled", "自动维护系统长期摘要", type="bool",
                        hint="有足够新原话时低频更新，不覆盖手工固定内容，可在固定记忆页撤销。"),
            ConfigField("recall_fact_limit", "单次召回事实上限（深查最多 4 条）", type="number", minimum=1, maximum=40),
            ConfigField("recall_episode_limit", "情景锚点上限（联想最多 3 条，深查 4 条，游戏 2 条）", type="number", minimum=0, maximum=20),
            ConfigField(
                "memory_chain_enabled",
                "启用链式记忆",
                type="bool",
                hint="开启后会在锚点记忆周围沿时间/内容链多带几条；关闭时与旧检索完全一致。",
            ),
            ConfigField(
                "read_width_coefficient",
                "读取宽度 W",
                type="number",
                minimum=0,
                maximum=3,
                hint="0=只取锚点；1=多带一层相邻记忆；2/3=更大范围（更慢更贵）。",
            ),
            ConfigField(
                "max_inject_packets",
                "最多注入记忆包",
                type="number",
                minimum=2,
                maximum=12,
                hint="仅原有召回开启链式扩散时生效，含锚点及相邻记忆。",
            ),
            ConfigField(
                "memory_storage_budget_gb",
                "主数据库压缩提示阈值（GiB）",
                type="number",
                minimum=1,
                maximum=100,
                hint="默认 20 GiB。主数据库达到此大小时检查可压缩的记忆包。出现预览后由你确认，期间继续保存新记忆。",
            ),
            ConfigField(
                "gc_min_age_days",
                "新记忆保护期（天）",
                type="number",
                minimum=7,
                maximum=365,
                hint="低于这个天数的包绝不压缩，避免新记忆还没来得及被读取就被合并。",
            ),
            ConfigField(
                "gc_min_idle_days",
                "最近未使用保护（天）",
                type="number",
                minimum=1,
                maximum=180,
                hint="最近被读取/注入过的包，即使很旧也先跳过。",
            ),
            ConfigField(
                "gc_lock_retrieved_threshold",
                "读取次数锁定阈值",
                type="number",
                minimum=1,
                maximum=500,
                hint="retrieved_count 达到后自动固定；调用宽泛，默认高于旧值。",
            ),
            ConfigField(
                "gc_lock_injected_threshold",
                "注入次数锁定阈值",
                type="number",
                minimum=1,
                maximum=300,
                hint="真正进入 prompt 的次数达到后自动固定，比读取次数更可信。",
            ),
            ConfigField(
                "gc_lock_used_threshold",
                "实际使用锁定阈值",
                type="number",
                minimum=1,
                maximum=100,
                hint="预留的实际使用计数达到后自动固定。",
            ),
            ConfigField(
                "max_fuzzy_packets",
                "模糊包上限",
                type="number",
                minimum=100,
                maximum=200000,
                hint="压缩产物不占原始活跃包上限，但占这个独立预算。",
            ),
            ConfigField(
                "max_active_packets",
                "活跃记忆包上限",
                type="number",
                minimum=50,
                maximum=5000,
                hint="超过后会把远期低价值记忆压缩成模糊印象（只归档，不删除）。",
            ),
            ConfigField(
                "packet_gc_after_days",
                "多久算远期记忆(天)",
                type="number",
                minimum=3,
                maximum=365,
            ),
            ConfigField(
                "gc_max_groups",
                "每次最多压缩几组",
                type="number",
                minimum=1,
                maximum=10,
            ),
            ConfigField(
                "resurface_enabled",
                "允许她偶尔想起旧事",
                type="bool",
                hint="隔几天从旧记忆里挑一条自然提起；每周有次数上限。",
            ),
            ConfigField(
                "resurface_weekly_max",
                "每周最多想起几次",
                type="number",
                minimum=0,
                maximum=7,
            ),
            ConfigField(
                "typing_indicator_enabled",
                "私聊显示「正在输入」",
                type="bool",
                hint="NapCat 扩展能力，仅私聊生效；失败会静默跳过。",
            ),
            ConfigField(
                "max_reply_delay_ms",
                "单条回复最长等待(毫秒)",
                type="number",
                minimum=1000,
                maximum=120000,
                hint="真实思考 + 拟真停顿的总预算；超过就不再额外 sleep。",
            ),
            ConfigField(
                "life_schedule_enabled",
                "启用生活作息",
                type="bool",
                hint="按 24 小时作息表自动更新「正在做什么/在哪/是否空闲」。",
            ),
            ConfigField(
                "life_schedule_templates_enabled",
                "每日生活导演与结构化日程",
                type="bool",
                hint="开启后由每日导演在校历作息上补充未来生活细节。模型不可用时使用本地日程。",
            ),
            ConfigField("life_appointments_enabled", "共同约定自动调整日程", type="bool",
                        hint="共同活动可安排在七天内。导演按进度考虑等待、准备或联系。关闭后保留已写入安排。"),
            ConfigField(
                "life_seasonal_search_enabled",
                "天气与时令检索种子",
                type="bool",
                hint="导演使用已缓存天气和可选的东京公开时令素材。此开关控制时令联网检索，天气由天气设置控制。",
            ),
            ConfigField(
                "ffmpeg_path",
                "ffmpeg 路径",
                hint="语音包 runtime 自带 ffmpeg；用于视频抽帧/抽音轨。",
            ),
            ConfigField(
                "ffprobe_path",
                "ffprobe 路径",
                hint="同目录的 ffprobe。",
            ),
            ConfigField(
                "video_max_seconds",
                "视频最长处理(秒)",
                type="number",
                minimum=10,
                maximum=600,
            ),
            ConfigField("omni_reply_focus", "媒体分享 · 表达偏好", hint="可选。补充她倾向留意的细节，核心人设和实际感知范围仍生效。"),
            ConfigField("companion_media_upload_mb", "伴侣 · 单份影音附件上限（MiB）", type="number", minimum=0, maximum=384,
                        hint="0 关闭文件上传，不影响链接。附件交给 Omni 分析，使用模型额度，原件按 15 天保留。"),
            ConfigField("companion_voice_enabled", "伴侣 · 语音转文字", type="bool", hint="控制伴侣语音输入。全云转写时也控制 QQ 语音识别。电脑热键另有自动发送开关。"),
            ConfigField("voice_cloud_only", "语音输入 · 全部云端转写", type="bool",
                        hint="按键、网页、电脑、手机和已启用的 QQ 语音统一交百炼标准接口，按量计费。覆盖游戏及离线设置，失败不改用电脑。本开关不控制语音合成。"),
            ConfigField("voice_cloud_model", "语音输入 · 云端转写模型",
                        hint="使用非实时、支持音频输入和文本输出的 Omni 模型。使用百炼标准 API，不消耗 Token Plan。"),
            ConfigField("voice_hint_terms", "语音输入 · 转写词表（实验）",
                        hint="留空停用。只填愿意随语音发给云模型的专名或读音，逗号分隔，最多 16 个，每个 24 字内。纠错后可在这里手动增删。"),
            ConfigField("voice_hint_watch", "语音输入 · 附带当前陪伴标题（实验）", type="bool",
                        hint="只在伴侣云转写时带上正在陪看的视频或游戏名称（前 36 字），不带聊天记录。关闭可单独使用词表。"),
            ConfigField("companion_voice_cloud_fallback", "电脑离线时允许云端转写", type="bool", hint="仅在关闭全云转写后生效。离线时使用云端转写模型，可能计费。"),
            ConfigField("omni_acoustic_cues", "音乐 · 辅助测量音轨变化", type="bool", hint="从实际音频提取明显的频率和音量变化，供模型对照，详情在分享笔记的调用回执中。"),
            ConfigField("omni_share_model", "音乐与视频 · Omni 模型", hint="使用支持音视频输入的百炼模型。"),
            ConfigField("omni_video_fps", "Omni 视频 · 送入模型的片段帧率", type="number", minimum=1, maximum=8,
                        hint="本地转码时每秒保留的画面数，音轨与画面一起发送。服务端可能再次采样。"),
            ConfigField("omni_note_reuse_seconds", "追问 · 笔记匹配距离（秒）", type="number", minimum=0, maximum=30),
            ConfigField("bili_pc_fallback", "B 站视频 · 电脑协助读取", type="bool",
                        hint="云端读不到公开视频时，已配对的 Windows 电脑尝试读取并上传到云端分析。仅传链接与媒体，不使用浏览器登录信息。"),
            ConfigField("omni_shares_enabled", "用千问 Omni 感知分享的音乐和视频", type="bool",
                        hint="QQ 音乐卡片、音视频附件和哔哩哔哩分享使用普通百炼接口。普通语音继续转写。"),
            ConfigField(
                "video_max_frames",
                "备用视频识图 · 每条最多抽取的画面",
                type="number",
                minimum=1,
                maximum=48,
                hint="关闭 Omni 时用于 QQ 视频附件。按时间顺序分组识图，最多 48 帧；更多画面可能增加等待和调用次数。",
            ),
            ConfigField("media_invited_enabled", "允许受邀听电脑声音", type="bool",
                        hint="在聊天中明确邀请时，听一次当前播放设备的声音。"),
            ConfigField(
                "media_listen_enabled",
                "听电脑里播放的声音",
                type="bool",
                hint="按设定间隔用 WASAPI loopback 抓一小段系统声音；只存文字印象。默认关闭。",
            ),
            ConfigField(
                "media_listen_seconds",
                "每次抓几秒",
                type="number",
                minimum=3,
                maximum=60,
            ),
            ConfigField(
                "media_listen_interval_minutes",
                "最短间隔(分钟)",
                type="number",
                minimum=1,
                maximum=240,
            ),
            ConfigField(
                "audio_tags_enabled",
                "听出乐器/环境声",
                type="bool",
                hint="用 AST 模型给语音加一句文字印象（钢琴/吉他/唱歌/雨声），不识别歌名。",
            ),
            ConfigField(
                "audio_tag_python",
                "音频标签 Python",
                hint="需要 transformers + torch 的便携 runtime。",
            ),
            ConfigField(
                "audio_tag_model_dir",
                "音频标签模型目录",
                hint="AST AudioSet 模型目录。",
            ),
            ConfigField(
                "audio_tag_timeout_seconds",
                "音频标签超时(秒)",
                type="number",
                minimum=10,
                maximum=300,
            ),
            ConfigField(
                "asr_enabled",
                "本机语音识别（ASR）",
                type="bool",
                hint="仅在关闭全云转写后使用本机 faster-whisper。",
            ),
            ConfigField("asr_prewarm", "启动时预热语音识别", type="bool",
                        hint="关闭时收到语音才加载；节省显存，但第一条语音需等待加载。"),
            ConfigField("asr_idle_minutes", "ASR 空闲释放（分钟）", type="number", minimum=0, maximum=1440,
                        hint="只计算语音识别使用时间，0 表示保持加载。"),
            ConfigField(
                "asr_python",
                "ASR Python",
                hint="桌宠语音包 runtime 的 python.exe 路径。",
            ),
            ConfigField(
                "asr_device", "语音转写设备", type="select", restart=True,
                options=(("cuda", "NVIDIA GPU"), ("cpu", "CPU"), ("auto", "自动")),
            ),
            ConfigField("asr_compute_type", "语音转写计算精度", restart=True, hint="例如 float16、int8 或 default。"),
            ConfigField(
                "asr_model_dir",
                "ASR 模型目录",
                hint="faster-whisper 模型目录（含 model.bin）。",
            ),
            ConfigField(
                "asr_language",
                "ASR 语言",
                hint="默认 zh。",
            ),
            ConfigField(
                "asr_timeout_seconds",
                "ASR 超时(秒)",
                type="number",
                minimum=10,
                maximum=600,
            ),
            ConfigField(
                "tts_enabled",
                "让她说话（TTS）",
                type="bool",
                hint="使用本地 GPT-SoVITS api_v2（默认 9880）；支持按需启动，失败自动退回文字。",
            ),
            ConfigField(
                "tts_python",
                "TTS Python",
                hint="桌宠语音包 runtime 的 python.exe；用于一键启动 api_v2。",
            ),
            ConfigField(
                "tts_workdir",
                "TTS 工作目录",
                hint="语音包根目录（含 api_v2.py）。",
            ),
            ConfigField(
                "tts_server_config",
                "TTS 配置",
                hint="相对工作目录的 tts_infer.yaml 路径。",
            ),
            ConfigField(
                "tts_port",
                "TTS 端口",
                type="number",
                minimum=1024,
                maximum=65535,
            ),
            ConfigField("tts_on_demand", "语音请求时自动启动服务", type="bool",
                        hint="仅本地服务支持；已有外部/桌宠服务不会被自动接管或停止。"),
            ConfigField("tts_random_cold_start", "日常随机语音允许冷启动", type="bool",
                        hint="关闭时，随机语音仅在电脑合成服务已就绪时使用。明确点语音、角色主动选择语音及视频陪伴不受此项影响。"),
            ConfigField("tts_idle_minutes", "TTS 空闲释放（分钟）", type="number", minimum=0, maximum=1440,
                        hint="只释放本 bot 启动的服务；0 表示保持加载。"),
            ConfigField("companion_watch_enabled", "开启实时陪伴", type="bool",
                        hint="按本机授权观察画面和播放声音，接管游戏读屏。麦克风需另行按键开启。"),
            ConfigField("companion_watch_activity", "陪伴活动", type="select",
                        options=(("video", "一起看视频"), ("game", "一起玩游戏"))),
            ConfigField("companion_watch_video_voice", "陪看视频时持续使用语音", type="bool",
                        hint="保持电脑合成服务就绪，有对白就合成发送。关闭后按通常语音偏好处理。"),
            ConfigField("companion_watch_quiet_reaction", "陪看时允许桌宠安静回应", type="bool",
                        hint="仅在一起看视频且允许主动判断时生效。不额外采集或发送消息。"),
            ConfigField("companion_watch_split_voice", "陪看长对白分两段发送", type="bool",
                        hint="先发完整首句，播放时合成余下对白。每轮最多两段，短句和需要连读的内容整条发送。"),
            ConfigField("companion_watch_autoplay", "陪看语音送达后在电脑自动播放", type="bool",
                        hint="合成电脑播放一次。可在陪伴模式暂停、停止、调节音量或接到当前设备。"),
            ConfigField("companion_watch_instant_ptt", "陪看时按键说话直接提交", type="bool",
                        hint="只在一起看视频时跳过麦克风转写后的文字合并等待。"),
            ConfigField("companion_watch_title", "视频或游戏名称", hint="可留空，最多 120 字。"),
            ConfigField("companion_watch_interval_seconds", "观察间隔（秒）", type="number", minimum=15, maximum=180,
                        hint="观察越频繁，视觉和声音模型用量越大。"),
            ConfigField("companion_watch_audio_enabled", "采样电脑内部声音", type="bool",
                        hint="仅采集播放设备的声音，需本机授权。"),
            ConfigField("companion_watch_audio_seconds", "每次内录时长（秒）", type="number", minimum=4, maximum=15),
            ConfigField("companion_watch_auto_speak", "择机主动开口", type="bool", hint="关闭后只观察，仍可主动和小睦说话。"),
            ConfigField("companion_watch_min_speak_gap_seconds", "自然开口间隔参考（秒）", type="number",
                        minimum=30, maximum=600, hint="遇到精彩时刻可以提前开口。"),
            ConfigField("game_voice_input", "独立游戏模式的语音输入", type="select",
                        options=(("pause", "暂停"), ("local", "仅临时使用电脑"), ("cloud", "直接使用云模型")),
                        hint="仅关闭全云转写且未开启陪伴时生效。临时加载电脑模型可能掉帧，云模型可能计费。选择电脑时离线不自动改用云模型。"),
            ConfigField("game_screen_frequency", "游戏模式读屏频率", type="select",
                        options=(("low", "低频 · 15 分钟"), ("high", "高频 · 1 分钟")),
                        hint="只控制观察频率。画面无变化时不重复询问模型，高频会增加视觉用量。"),
            ConfigField("resource_game_mode", "游戏模式（节省显存）", type="bool",
                        hint="暂停语音合成和后台媒体采样。允许看屏幕后按所选频率观察一帧，发言通过启用的聊天渠道和桌宠气泡显示。"),
            ConfigField(
                "tts_autostart",
                "随 bot 自动启动 TTS",
                type="bool",
                hint="打开后 bot 启动时会顺带拉起语音服务；也可以用手动按钮。",
            ),
            ConfigField(
                "tts_api_url",
                "TTS 地址",
                hint="GPT-SoVITS api_v2 的地址。",
            ),
            ConfigField(
                "tts_ref_dir",
                "参考音频目录",
                hint="按情绪分 normal/excited/cold/doubt 子目录。",
            ),
            ConfigField(
                "tts_top_k",
                "TTS top_k",
                type="number",
                minimum=1,
                maximum=50,
                hint="越低越稳；桌宠默认 15。",
            ),
            ConfigField(
                "tts_top_p",
                "TTS top_p",
                type="float",
                minimum=0.1,
                maximum=1.0,
                hint="越低越平；桌宠默认 0.6。",
            ),
            ConfigField(
                "tts_temperature",
                "TTS 温度",
                type="float",
                minimum=0.1,
                maximum=1.5,
                hint="越低越克制；桌宠默认 0.6。",
            ),
            ConfigField(
                "tts_speed",
                "TTS 语速",
                type="float",
                minimum=0.5,
                maximum=1.5,
                hint="略快一点更贴若叶睦；默认 0.95。",
            ),
            ConfigField('tts_padding_seconds', '语音前后留白（秒）', type='float', minimum=0.5, maximum=1.0,
                        hint='每条音频前后至少留白此长度，默认0.75秒；不拉长人声，也不截短台词。'),
            ConfigField(
                "tts_timeout_seconds",
                "TTS 超时(秒)",
                type="number",
                minimum=5,
                maximum=180,
            ),
            ConfigField('tts_auto_normal_percent', '日常自发语音概率（%）', type='number', minimum=0, maximum=100),
            ConfigField('tts_auto_warm_percent', '开心/害羞时语音概率（%）', type='number', minimum=0, maximum=100),
            ConfigField('tts_auto_low_percent', '低落/担心时语音概率（%）', type='number', minimum=0, maximum=100),
            ConfigField('tts_auto_cooldown_minutes', '自发语音间隔（分钟）', type='number', minimum=0, maximum=120,
                        hint='明确要求语音时不受随机概率和间隔限制；总开关与游戏模式仍有效。'),
            ConfigField(
                "screen_watch_enabled",
                "允许她看屏幕",
                type="bool",
                hint="平时只在你邀请时查看。游戏模式按所选频率查看。截图交给视觉模型处理，不保存原图。",
            ),
            ConfigField(
                "screen_capture_enabled",
                "允许截图给视觉模型",
                type="bool",
                hint="关闭后屏幕查看功能无法读取画面。",
            ),
            ConfigField(
                "screen_keep_days",
                "屏幕印象保留天数",
                type="number",
                minimum=0,
                maximum=365,
                hint="0 表示不保留历史文字。",
            ),
            ConfigField(
                "weather_enabled",
                "天气提醒",
                type="bool",
                hint="国内直连中国气象局公开天气数据；失败保留旧缓存并标记过期。",
            ),
            ConfigField(
                "weather_city",
                "天气城市",
                hint="按城市查找气象站；重名城市可填写下方气象站编号。",
            ),
            ConfigField("weather_station_id", "气象站编号（可选）",
                        hint="留空按城市查询；北京为 54511。填写后以该站为准。"),
            ConfigField(
                "weather_lat",
                "纬度",
                hint="旧版坐标保留；当前查询使用城市或气象站编号。",
                type="float",
                minimum=-90,
                maximum=90,
            ),
            ConfigField(
                "weather_lon",
                "经度",
                hint="旧版坐标保留；当前查询使用城市或气象站编号。",
                type="float",
                minimum=-180,
                maximum=180,
            ),
            ConfigField(
                "life_tick_minutes",
                "生活心跳间隔(分钟)",
                type="number",
                minimum=1,
                maximum=60,
                hint="多久把作息同步进状态一次；纯程序，不花 token。",
            ),
            ConfigField(
                "emotion_half_life_minutes",
                "情绪半衰期(分钟)",
                type="number",
                minimum=30,
                maximum=1440,
            ),
            ConfigField(
                "max_pinned_packets",
                "固定记忆包上限",
                type="number",
                minimum=10,
                maximum=2000,
                hint="重要到值得永久保留的包最多多少条，满了以后新包不再自动固定。",
            ),
        ),
    ),
    ConfigSection(
        key="pacing",
        title="打字节奏与作息",
        description="决定她「像不像真人」。",
        fields=(
            ConfigField("typing_ms_per_char_min", "每字最少毫秒", type="number", minimum=0, maximum=500),
            ConfigField("typing_ms_per_char_max", "每字最多毫秒", type="number", minimum=0, maximum=500),
            ConfigField("typing_delay_min_ms", "最短延迟(ms)", type="number", minimum=0, maximum=60000),
            ConfigField("typing_delay_max_ms", "最长延迟(ms)", type="number", minimum=0, maximum=60000),
            ConfigField("max_bubbles", "普通回复气泡上限（不要求凑满）", type="number", minimum=1, maximum=10),
            ConfigField("bubble_gap_min_ms", "气泡间隔最小(ms)", type="number", minimum=0, maximum=10000),
            ConfigField("bubble_gap_max_ms", "气泡间隔最大(ms)", type="number", minimum=0, maximum=10000),
            ConfigField("debounce_seconds", "消息合并等待(秒)", type="float", minimum=0.0, maximum=15.0,
                        hint="他连发几条时，等这么久再一起回。0 = 不合并。"),
            ConfigField("clock_report_guard", "发送前校对当前报时", type="bool",
                        hint="校对明确的当前报时。开启邀约与手头安排时，也核对一小时内能唯一匹配的约定时刻。保留引用和改约建议。"),
            ConfigField("sleep_start", "通常就寝时间", type="time"),
            ConfigField("night_grace_minutes", "交谈或陪看最多推迟入睡（分钟，0 为到点睡）", type="number", minimum=0, maximum=180),
            ConfigField("sleep_end", "睡眠结束", type="time",
                        hint="睡眠期间静默保存来信，醒后按收到顺序读取并回复。"),
            ConfigField("daily_send_limit", "全局每日发送上限", type="number", minimum=10, maximum=5000,
                        hint="防风控的硬上限。分对象的额度在「接入控制」页单独设置，留空则用这个值。"),
            ConfigField("daily_token_limit", "全局每日 token 上限", type="number", minimum=0,
                        hint="0 = 不限。分对象也可以各自设上限。"),
        ),
    ),
    ConfigSection(
        key="proactive",
        title="主动消息",
        description="她什么时候会自己找你说话。",
        fields=(
            ConfigField("proactive_enabled", "启用主动消息", type="bool"),
            ConfigField("proactive_bedtime_daily", "睡前晚安", type="bool", hint="默认开启。"),
            ConfigField("proactive_greet_daily", "每日首次上线招呼", type="bool", hint="默认关闭。"),
            ConfigField("proactive_daily_max", "自主联系每日上限（个人额度优先）", type="number", minimum=0),
            ConfigField("proactive_cooldown_min", "两次之间最少间隔(分钟)", type="number", minimum=5, maximum=1440),
            ConfigField("proactive_max_unanswered", "连续未回应几次后闭嘴", type="number", minimum=1, maximum=10),
            ConfigField(
                "proactive_idle_minutes",
                "他多久没说话才允许开口(分钟)",
                type="number",
                minimum=5,
                maximum=1440,
                hint="硬性间隔：他最后一条消息到现在不足这么多分钟，她就不许主动开口。默认 45。",
            ),
            ConfigField(
                "proactive_schedule_enabled",
                "启用定时会话",
                type="bool",
                hint="自然亲密开启时在设定时间附近考虑联系，占用每日自主额度。关闭自然亲密后恢复原定时会话。",
            ),
            ConfigField(
                "proactive_schedule_times",
                "定时会话时间",
                hint="24 小时制，逗号分隔，例如 09:30,13:00,21:30。",
            ),
            ConfigField(
                "proactive_tick_minutes", "检查间隔(分钟)", type="number", minimum=1, maximum=180,
                hint="多久检定一次该不该开口。保存后立即生效（当前这一轮等待结束后按新间隔走）。",
            ),
            ConfigField("sticker_enabled", "启用表情包", type="bool"),
            ConfigField(
                "sticker_probability",
                "附带表情包概率",
                type="float",
                minimum=0.0,
                maximum=1.0,
                hint="旧版兼容值，R44 已停用。在「表情包」页管理选图。",
            ),
        ),
    ),
    ConfigSection(
        key="vision",
        title="识图与记忆",
        description="看图、归纳、备份的开关。",
        fields=(
            ConfigField("vision_enabled", "启用识图", type="bool"),
            ConfigField("vision_max_images", "单条消息最多识别几张", type="number", minimum=1, maximum=10),
            ConfigField("consolidate_min_messages", "攒够几条对话才归纳", type="number", minimum=2, maximum=200,
                        restart=True),
            ConfigField("consolidation_window_minutes", "连续对话归纳窗口（分钟）", type="number", minimum=5, maximum=240, restart=True),
            ConfigField("consolidation_idle_minutes", "短聊静默归纳（分钟）", type="number", minimum=5, maximum=240, restart=True),
            ConfigField("consolidation_time_min_messages", "时间归纳最少消息数", type="number", minimum=2, maximum=20, restart=True),
            ConfigField("adaptation_auto_apply", "自动启用通过复核的新习惯", type="bool"),
            ConfigField("consolidate_batch_size", "单次归纳最多吃几条", type="number", minimum=4, maximum=200,
                        restart=True),
            ConfigField("maintenance_at", "每日保养时间", type="time", restart=True),
            ConfigField("backup_interval_minutes", "自动备份间隔(分钟)", type="number", minimum=10, maximum=1440),
            ConfigField("mirror_at", "导出 JSON 快照时间", type="time", restart=True),
        ),
    ),
    ConfigSection(
        key="system",
        title="服务与安全",
        description="这几项改完必须重启进程才生效。",
        fields=(
            ConfigField("timezone", "生活与日程时区", restart=True, hint="IANA 时区，例如 Asia/Shanghai。"),
            ConfigField("admin_host", "监听地址", restart=True, hint="只在本机用就保持 127.0.0.1。"),
            ConfigField("admin_port", "监听端口", type="number", restart=True, minimum=1, maximum=65535),
            ConfigField("admin_token", "后台访问密码", type="password", secret=True, restart=True,
                        hint="留空 = 不校验（仅适合本机访问）。远程访问务必设置。"),
            ConfigField(
                "log_level",
                "日志级别",
                type="select",
                options=(("DEBUG", "DEBUG"), ("INFO", "INFO"), ("WARNING", "WARNING"), ("ERROR", "ERROR")),
            ),
            ConfigField("perspective_log_prompts", "在本地透视日志记录提示词", type="bool"),
            ConfigField("perspective_log_keep_days", "透视日志保留天数", type="number", minimum=1, maximum=365, restart=True),
            ConfigField("reply_diagnostics_enabled", "记录回复失败诊断", type="bool",
                        hint="即时生效。记录每轮处理摘要及失败正文片段，不调用模型；本地文件最多约20MB。"),
        ),
    ),
)

# key -> ConfigField，便于查表
CONFIG_FIELDS: dict[str, ConfigField] = {
    field.key: field for section in CONFIG_SECTIONS for field in section.fields
}


def _parse_int_list(raw: str | list[int] | None) -> list[int]:
    if raw is None or raw == "":
        return []
    if isinstance(raw, list):
        return [int(x) for x in raw]
    return [int(part.strip()) for part in str(raw).split(",") if part.strip()]


def _parse_time(raw: str | time) -> time:
    if isinstance(raw, time):
        return raw
    text = str(raw).strip()
    hh, _, mm = text.partition(":")
    return time(hour=int(hh), minute=int(mm or 0))


class LLMSlot(BaseModel):
    """一个模型槽位。四个槽位结构相同，只是用途不同。"""

    base_url: str
    api_key: str = ""
    model: str
    temperature: float = 1.0
    max_tokens: int = 2048
    reasoning_effort: str = ""
    enable_thinking: bool | None = None
    thinking_budget: int | None = Field(default=None, ge=1)

    @property
    def chat_completions_url(self) -> str:
        return self.base_url.rstrip("/") + "/chat/completions"

    @property
    def embeddings_url(self) -> str:
        return self.base_url.rstrip("/") + "/embeddings"

    @property
    def configured(self) -> bool:
        return bool(self.api_key and self.model and self.base_url)


class TypingPacing(BaseModel):
    """打字延迟与分段的节奏参数。"""

    ms_per_char_min: int = 40
    ms_per_char_max: int = 90
    delay_min_ms: int = 1200
    delay_max_ms: int = 12000
    bubble_gap_min_ms: int = 850
    bubble_gap_max_ms: int = 1250
    max_bubbles: int = 5


def reply_bubble_limit(settings) -> int:
    return max(1, min(10, int(getattr(settings, "max_bubbles", 3))))


def recall_limits(settings, *, relevant=False, compact=False, proactive=False):
    budget = int(getattr(settings, "recall_budget_tokens", 4000))
    episodes = int(getattr(settings, "recall_episode_limit", 5))
    facts = int(getattr(settings, "recall_fact_limit", 12))
    if compact:
        budget, episodes = min(900, budget), min(2, episodes)
    if proactive:
        budget = min(2400, budget)
    if relevant:
        episodes, facts = min(4, episodes), min(4, facts)
    packets = episodes
    if not compact and not relevant and episodes and getattr(settings, "memory_chain_enabled", False) and getattr(settings, "read_width_coefficient", 0):
        packets = int(settings.max_inject_packets)
        episodes = min(episodes, packets)
    return {"tokens": budget, "episodes": episodes, "facts": facts, "packets": packets}


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="MUTSUMI_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # ------------------------------------------------------------- 基础
    env: str = "dev"
    timezone: str = "Asia/Shanghai"
    data_dir: Path = Path("./data")
    bot_nickname: str = "若叶睦"
    self_id: int = 0
    # Mortis 是她的舞台面具。默认关闭 = 她自始至终都是唯一且纯粹的若叶睦，
    # 面具设定既不会被注入 prompt，也不会在极端情境下被触发。
    mortis_enabled: bool = False
    persona_engine: Literal["legacy", "compiled"] = "legacy"

    # ------------------------------------------------------------- 图像生成
    image_gen_enabled: bool = False
    chat_photo_enabled: bool = True
    image_gen_provider: Literal["minimax", "qwen", "openai_compat", "gemini"] = "minimax"
    image_gen_base_url: str = "https://api.minimaxi.com/v1"
    image_gen_api_key: str = Field("", repr=False)
    image_gen_model: str = "MiniMax-H3-Image"
    image_gen_resolution: Literal["1k", "2k"] = "2k"
    image_gen_default_style: Literal["auto", "scenery_pov", "photo_2_5d", "anime_2d"] = "auto"
    image_gen_daily_max: int = Field(6, ge=0, le=20)
    image_gen_unit_price_cny: float = Field(0.15, ge=0.0, le=10.0)
    image_gen_daily_budget_cny: float = Field(0.0, ge=0.0, le=50.0)
    image_gen_use_references: bool = True

    moments_enabled: bool = True
    moments_caption_review: bool = True
    moments_caption_style: str = Field("", max_length=240)
    moments_daily_max: int = Field(3, ge=0, le=8)
    moments_cooldown_hours: int = Field(5, ge=0, le=48)
    moments_auto_image: bool = True
    moments_comment_delay_min_sec: int = Field(25, ge=0, le=300)
    moments_comment_delay_max_sec: int = Field(90, ge=0, le=600)

    # ------------------------------------------------------------- QQ / OneBot
    # 默认走反向 WS：机器人先起来监听，NapCat 连过来。这样不用在配置里
    # 到处填地址，也避免 token 出现在 URL 里。
    onebot_mode: Literal["forward", "reverse"] = "reverse"
    qq_channel_enabled: bool = True
    client_channel_enabled: bool = True
    client_link_enabled: bool = False
    client_link_port: int = Field(19471,ge=1024,le=65535)
    handoff_timeout_seconds: int = Field(60, ge=10, le=600)
    cloud_brain_mode: bool = False
    remote_tts_enabled: bool = False
    remote_tts_timeout_seconds: int = Field(90, ge=3, le=180)
    onebot_ws_url: str = "ws://127.0.0.1:3001"
    onebot_access_token: str = ""
    onebot_reverse_path: str = "/ws/onebot"
    onebot_reverse_token: str = ""

    # NoDecode：告诉 pydantic-settings 别把这些字段当 JSON 解析，
    # 交给我们自己的 validator 处理「逗号分隔」这种人类写法。
    allowed_users: Annotated[list[int], NoDecode] = Field(default_factory=list)
    allow_groups: bool = False
    # 群聊响应方式：mention = 只在被点名（@她 / 叫名字）时回；always = 每句都回；never = 只看不回
    group_reply_mode: Literal["mention", "always", "never"] = "mention"
    # 群里叫这些名字她会应声（机器人昵称永远算一个）
    group_trigger_names: str = "小睦"
    # 群里额外读取哪个账号的私人记忆（0 = 不读）。
    #
    # 填一个 QQ 号：群里跟她说话时，除了群分区，还会读这个人的私人分区——
    # 于是她在群里也记得你是谁、你们之间是什么关系。
    # **只认这一个账号**，不按发言人走：群里其他人 @ 她不会带出任何别人的私人记忆。
    group_memory_account: int = 0
    allowed_groups: Annotated[list[int], NoDecode] = Field(default_factory=list)

    # ------------------------------------------------------------- 后台
    admin_host: str = "127.0.0.1"
    admin_port: int = 8080
    admin_token: str = ""

    # NapCat（协议端）安装路径，后台「QQ 连接」页用来自动启动
    napcat_path: str = ""
    napcat_autostart: bool = True
    napcat_webui_url: str = "http://127.0.0.1:6099/webui"

    # ------------------------------------------------------------- 模型槽位（扁平声明，见 llm_slots）
    llm_chat_base_url: str = "https://dashscope.aliyuncs.com/compatible-mode/v1"
    llm_chat_api_key: str = ""
    llm_chat_model: str = "qwen-plus-character"
    document_study_enabled: bool = True
    screenshot_study_enabled: bool = False
    schedule_reading_enabled: bool = True
    schedule_reading_cooldown_hours: int = Field(default=0, ge=0, le=168)
    schedule_reading_daily_max: int = Field(default=4, ge=0, le=10)
    life_autonomous_outcomes: bool = True
    practice_reflection_enabled: bool = True
    interest_views_enabled: bool = True
    schedule_free_moment_enabled: bool = True
    web_research_model: str = "qwen3.7-plus"
    llm_chat_temperature: float = 1.02
    llm_chat_max_tokens: int = 3072
    llm_chat_reasoning_effort: str = ""
    llm_chat_thinking_mode: Literal["default", "on", "off"] = "default"
    llm_chat_thinking_budget: int = Field(default=0, ge=0)

    # 图片理解槽位（默认接 DeepSeek 的视觉实验模型）
    #
    # 角色模型是纯文本的，看图必须先经这里转成描述。默认值放在 DeepSeek 上，
    # 是因为它的 `-vision-exp` 便宜且走标准 OpenAI 兼容的 image_url；
    # 想换回通义千问，把下面两行换成
    #   https://dashscope.aliyuncs.com/compatible-mode/v1 + qwen3-vl-plus
    # 即可（四个槽位互相独立，和角色模型用哪家没关系）。
    llm_vision_base_url: str = "https://api.deepseek.com/v1"
    llm_vision_api_key: str = ""
    llm_vision_model: str = "deepseek-v4-flash-vision-exp"
    llm_vision_temperature: float = 0.2
    llm_vision_max_tokens: int = 1024

    llm_summarize_base_url: str = "https://dashscope.aliyuncs.com/compatible-mode/v1"
    llm_summarize_thinking_mode: Literal["default", "on", "off"] = "default"
    llm_summarize_thinking_budget: int = Field(default=0, ge=0)
    llm_summarize_api_key: str = ""
    llm_summarize_model: str = "qwen-plus"
    llm_summarize_temperature: float = 0.4
    llm_summarize_max_tokens: int = 8192

    llm_embedding_base_url: str = "https://dashscope.aliyuncs.com/compatible-mode/v1"
    llm_embedding_api_key: str = ""
    llm_embedding_model: str = "text-embedding-v4"

    # ------------------------------------------------------------- 拟人化
    typing_ms_per_char_min: int = 40
    typing_ms_per_char_max: int = 90
    typing_delay_min_ms: int = 1200
    typing_delay_max_ms: int = 12000
    bubble_gap_min_ms: int = 850
    bubble_gap_max_ms: int = 1250
    max_bubbles: int = 5
    # 兼容旧环境变量；v6.1 由当前情境决定长度。
    long_reply_probability: float = 0.35
    long_reply_max_bubbles: int = 5
    daily_send_limit: int = 400
    # 全局每日 token 上限（0 = 不限）。分对象的额度在「接入控制」页各自设置。
    daily_token_limit: int = 0
    # 用户连发几条时，等这么久（秒）再合并成一次回复。0 = 不合并。
    debounce_seconds: float = 8.0

    # 表情包
    sticker_enabled: bool = True
    # 每条回复附带表情包的概率。在「表情包」页有一排更好懂的档位可以调，
    # 这里留成 0~1 的数字是给「我就想要这个精确值」的人用的。
    sticker_probability: float = 0.05

    # 识图
    vision_enabled: bool = True
    # 一条消息最多识别几张图（防止一次发一堆图把额度烧光）
    vision_max_images: int = 3

    # ------------------------------------------------------------- 作息
    clock_report_guard: bool = True
    sleep_start: time = time(0, 30)
    night_grace_minutes: int = Field(default=75, ge=0, le=180)
    sleep_end: time = time(7, 30)
    sleep_reply_enabled: bool = True
    sleep_reply_text: str = "（睦正在睡觉。）"

    # ------------------------------------------------------------- 主动消息
    proactive_enabled: bool = True
    proactive_bedtime_daily: bool = True
    proactive_greet_daily: bool = False
    proactive_daily_max: int = 3
    proactive_cooldown_min: int = 90
    proactive_max_unanswered: int = 2
    # 硬性间隔：他最后一条消息到现在不足这么多分钟，就不许主动开口。
    # 用户 2026-10-19 定为 45 分钟，并在后台「主动消息」页可调。
    proactive_idle_minutes: int = 45
    # 每隔多久判断一次"要不要开口"（判断 ≠ 一定开口，还有概率与冷却把关）
    proactive_tick_minutes: int = 20
    proactive_schedule_enabled: bool = False
    proactive_schedule_times: str = ""
    autonomy_activity_enabled: bool = True
    autonomy_continuity: bool = True
    autonomy_curiosity_traces: bool = True
    event_autonomy_enabled: bool = False
    autonomy_limits_enabled: bool = False
    autonomy_album_enabled: bool = True
    autonomy_curiosity: int = Field(3, ge=1, le=5)
    autonomy_depth: int = Field(3, ge=1, le=5)
    autonomy_share: int = Field(2, ge=1, le=5)
    contact_life_enabled: bool = True
    contact_gesture_enabled: bool = True
    contact_wish_enabled: bool = True
    contact_near: int = Field(4, ge=1, le=5)
    contact_remote: int = Field(3, ge=1, le=5)
    autonomy_care: int = Field(4, ge=1, le=5)
    life_objects_enabled: bool = True
    day_assistant_enabled: bool = True
    day_infer_enabled: bool = True
    initiative_enabled: bool = False
    initiative_read_checks: int = Field(8, ge=0, le=16)
    initiative_post_checks: int = Field(6, ge=0, le=10)

    # ------------------------------------------------------------- 记忆
    # 攒够多少条未归纳消息就压一次；低于下限不压（避免把一句话压成一条记忆）
    consolidate_batch_size: int = 30
    consolidate_min_messages: int = 8
    consolidation_window_minutes: int = Field(20, ge=5, le=240)
    consolidation_idle_minutes: int = Field(30, ge=5, le=240)
    consolidation_time_min_messages: int = Field(4, ge=2, le=20)
    adaptation_auto_apply: bool = True
    # 每日保养时间（归档低价值事实 / 候选转正 / 裁剪老消息 / 情绪回归）
    maintenance_at: time = time(4, 30)
    # 自动备份间隔与每日镜像导出时间
    backup_interval_minutes: int = 360
    mirror_at: time = time(5, 10)
    # 每轮注入的检索预算（估算 token）
    recall_budget_tokens: int = 1600
    recall_fact_limit: int = 12
    recall_episode_limit: int = 5
    # 链式记忆：先选锚点，再沿时间/内容链扩散（W=0 时与旧行为一致）
    memory_chain_enabled: bool = True
    read_width_coefficient: int = 1
    max_inject_packets: int = 6
    max_active_packets: int = 300
    memory_storage_budget_gb: int = 20
    gc_min_age_days: int = 30
    gc_min_idle_days: int = 14
    gc_lock_retrieved_threshold: int = 30
    gc_lock_injected_threshold: int = 10
    gc_lock_used_threshold: int = 3
    max_fuzzy_packets: int = 20000
    packet_gc_after_days: int = 30
    gc_max_groups: int = 3
    max_pinned_packets: int = 200
    resurface_enabled: bool = True
    resurface_weekly_max: int = 3
    typing_indicator_enabled: bool = True
    max_reply_delay_ms: int = 60000
    life_schedule_enabled: bool = True
    life_schedule_templates_enabled: bool = False
    life_appointments_enabled: bool = True
    life_seasonal_search_enabled: bool = False
    life_tick_minutes: int = 5
    ffmpeg_path: str = Field(default_factory=lambda: _voice_default("runtime/ffmpeg.exe", "ffmpeg"))
    ffprobe_path: str = Field(default_factory=lambda: _voice_default("runtime/ffprobe.exe", "ffprobe"))
    video_max_seconds: int = 180
    omni_shares_enabled: bool = True
    omni_acoustic_cues: bool = True
    bili_pc_fallback: bool = True
    omni_reply_focus: str = ""
    companion_media_upload_mb: int = Field(384, ge=0, le=384)
    companion_voice_enabled: bool = True
    voice_cloud_only: bool = False
    voice_hint_terms: str = ""
    voice_hint_watch: bool = False
    voice_cloud_model: str = "qwen3.8-omni-flash"
    companion_voice_cloud_fallback: bool = True
    omni_share_model: str = "qwen3.8-omni-flash"
    omni_video_fps: int = 4
    omni_note_reuse_seconds: int = 4
    video_max_frames: int = 6
    media_invited_enabled: bool = False
    media_listen_enabled: bool = False
    media_listen_seconds: int = 10
    media_listen_interval_minutes: int = 30
    audio_tags_enabled: bool = True
    audio_tag_python: str = Field(default_factory=lambda: _voice_default("runtime/python.exe", sys.executable))
    audio_tag_model_dir: str = ""
    audio_tag_timeout_seconds: int = 60
    asr_enabled: bool = True
    asr_prewarm: bool = False
    asr_idle_minutes: int = 5
    asr_python: str = Field(default_factory=lambda: _voice_default("runtime/python.exe", sys.executable))
    asr_model_dir: str = ""
    asr_language: str = "zh"
    asr_device: str = "cuda"
    asr_compute_type: str = "float16"
    asr_timeout_seconds: int = 180
    tts_enabled: bool = False
    tts_api_url: str = "http://127.0.0.1:9880"
    tts_python: str = Field(default_factory=lambda: _voice_default("runtime/python.exe"))
    tts_workdir: str = Field(default_factory=lambda: _voice_default("."))
    tts_server_config: str = "GPT_SoVITS/configs/tts_infer.yaml"
    tts_port: int = 9880
    tts_autostart: bool = False
    tts_on_demand: bool = True
    tts_random_cold_start: bool = False
    tts_idle_minutes: int = 5
    game_voice_input: Literal["pause", "local", "cloud"] = "pause"
    game_screen_frequency: Literal["low", "high"] = "low"
    companion_watch_enabled: bool = False
    companion_watch_instant_ptt: bool = True
    companion_watch_video_voice: bool = True
    companion_watch_quiet_reaction: bool = True
    companion_watch_split_voice: bool = True
    companion_watch_autoplay: bool = True
    companion_watch_activity: Literal["video", "game"] = "video"
    companion_watch_title: str = Field("", max_length=120)
    companion_watch_interval_seconds: int = 30
    companion_watch_audio_enabled: bool = True
    companion_watch_audio_seconds: int = 8
    companion_watch_auto_speak: bool = True
    companion_watch_min_speak_gap_seconds: int = 90
    resource_game_mode: bool = False
    tts_ref_dir: str = ""
    tts_timeout_seconds: int = 60
    tts_auto_normal_percent: int = Field(default=10, ge=0, le=100)
    tts_auto_warm_percent: int = Field(default=35, ge=0, le=100)
    tts_auto_low_percent: int = Field(default=20, ge=0, le=100)
    tts_auto_cooldown_minutes: int = Field(default=5, ge=0, le=120)
    tts_top_k: int = 15
    tts_top_p: float = 0.6
    tts_temperature: float = 0.6
    tts_speed: float = 1.05
    tts_padding_seconds: float = Field(default=0.75, ge=0.5, le=1.0)
    screen_watch_enabled: bool = False
    screen_watch_interval_minutes: int = 10
    screen_capture_enabled: bool = True
    screen_keep_days: int = 14
    weather_enabled: bool = True
    weather_city: str = "北京"
    weather_station_id: str = ""
    weather_lat: float = 39.90
    weather_lon: float = 116.40
    emotion_half_life_minutes: int = 180
    # 回传给模型的最近多少条原始消息
    summary_review_mode: Literal["off", "suggest", "auto"] = "off"
    summary_review_model: str = ""
    summary_review_max_tokens: int = Field(8192, ge=1024, le=32768)
    summary_review_timeout: int = Field(90, ge=15, le=180)
    summary_review_expert: str = ""
    summary_review_expert_tokens: int = Field(4096, ge=1024, le=32768)
    summary_review_thinking: Literal["provider", "on", "off"] = "provider"
    summary_review_trigger: Literal["dispute", "important", "all"] = "important"
    summary_review_topics: bool = True
    summary_review_later: bool = False
    memory_care_continuation: bool = True
    companion_memory_mode: Literal["legacy", "ondemand", "hybrid"] = "legacy"
    history_turns: int = 30
    # ------------------------------------------------------------- 调试
    log_level: str = "INFO"
    perspective_log_prompts: bool = True
    perspective_log_keep_days: int = 14
    reply_diagnostics_enabled: bool = True
    system_summary_enabled: bool = True
    portrait_context_mode: Literal["related", "asked", "off"] = "related"
    companion_enabled: bool = True
    dual_pass_mode: Literal["off", "shadow", "active"] = "active"
    misunderstanding_enabled: bool = True
    dialog_choice_enabled: bool = True
    llm_director_model: str = ""
    llm_director_escalation_model: str = ""
    llm_companion_chat_model: str = ""
    dual_pass_timeout_seconds: float = Field(default=15.0, ge=0.1, le=120)
    companion_quality: Literal['provider', 'custom'] = 'provider'
    adaptive_thinking_enabled: bool = True
    thinking_ordinary_tokens: int = Field(default=3072, ge=1024, le=32768)
    thinking_complex_tokens: int = Field(default=12288, ge=1024, le=32768)
    thinking_background_tokens: int = Field(default=12288, ge=1024, le=32768)
    background_output_tokens: int = Field(default=8192, ge=1024, le=16000)

    # ------------------------------------------------------------- validators
    @field_validator("companion_watch_interval_seconds", "companion_watch_audio_seconds",
                     "companion_watch_min_speak_gap_seconds")
    @classmethod
    def clamp_watch(cls, value, info):
        return _clamp(CONFIG_FIELDS[info.field_name], value)

    @field_validator("allowed_users", "allowed_groups", mode="before")
    @classmethod
    def _v_int_list(cls, v: object) -> list[int]:
        return _parse_int_list(v)  # type: ignore[arg-type]

    @field_validator("sleep_start", "sleep_end", "maintenance_at", "mirror_at", mode="before")
    @classmethod
    def _v_time(cls, v: object) -> time:
        return _parse_time(v)  # type: ignore[arg-type]

    # ------------------------------------------------------------- derived
    @property
    def typing(self) -> TypingPacing:
        return TypingPacing(
            ms_per_char_min=self.typing_ms_per_char_min,
            ms_per_char_max=self.typing_ms_per_char_max,
            delay_min_ms=self.typing_delay_min_ms,
            delay_max_ms=self.typing_delay_max_ms,
            bubble_gap_min_ms=self.bubble_gap_min_ms,
            bubble_gap_max_ms=self.bubble_gap_max_ms,
            max_bubbles=self.max_bubbles,
        )

    def llm_slot(self, name: LLMSlotName) -> LLMSlot:
        prefix = f"llm_{name}_"
        data: dict[str, object] = {}
        for field in ("base_url", "api_key", "model", "temperature", "max_tokens"):
            value = getattr(self, prefix + field, None)
            if value is not None:
                data[field] = value
        if name == "chat" and self.llm_chat_reasoning_effort.strip():
            data["reasoning_effort"] = self.llm_chat_reasoning_effort.strip()
        if name in {"chat", "summarize"}:
            mode = getattr(self, prefix + "thinking_mode")
            budget = getattr(self, prefix + "thinking_budget")
            if mode != "default":
                data["enable_thinking"] = mode == "on"
            if budget and mode != "off":
                data["thinking_budget"] = budget
        if name == "embedding":
            data.setdefault("temperature", 0.0)
            data.setdefault("max_tokens", 0)
        return LLMSlot(**data)  # type: ignore[arg-type]

    @property
    def llm_slots(self) -> dict[str, LLMSlot]:
        return {name: self.llm_slot(name) for name in ("chat", "vision", "summarize", "embedding")}  # type: ignore[arg-type]

    # ------------------------------------------------------------- paths
    @property
    def db_path(self) -> Path:
        return self.data_dir / "mutsumi.db"

    @property
    def backups_dir(self) -> Path:
        return self.data_dir / "backups"

    @property
    def stickers_dir(self) -> Path:
        return self.data_dir / "stickers"

    @property
    def logs_dir(self) -> Path:
        return self.data_dir / "logs"

    @property
    def media_dir(self) -> Path:
        return self.data_dir / "media"

    def ensure_dirs(self) -> None:
        for path in (
            self.data_dir,
            self.backups_dir,
            self.stickers_dir,
            self.logs_dir,
            self.media_dir,
        ):
            path.mkdir(parents=True, exist_ok=True)

    def is_user_allowed(self, user_id: int) -> bool:
        return self.allowed_users == [user_id]

    def is_group_allowed(self, group_id: int) -> bool:
        return False

    # -------------------------------------------------- 运行时改写（后台图形界面）
    #
    # 后台保存配置时**就地改写这个实例**，而不是重建 Settings。
    # 所有组件持有的都是同一个对象引用，所以改完立即生效——这是热重载的关键。
    # 只有监听端口这类进程启动时就定死的东西需要重启（schema 里标了 restart）。

    def current_value(self, key: str) -> Any:
        value = getattr(self, key, None)
        if isinstance(value, time):
            return value.strftime("%H:%M")
        if isinstance(value, list | tuple):
            return list(value)
        return value

    def export_config(self, *, mask_secrets: bool = False) -> dict[str, Any]:
        """导出所有可编辑项。mask_secrets=True 时密钥只给掩码。"""
        out: dict[str, Any] = {}
        for key, field in CONFIG_FIELDS.items():
            value = self.current_value(key)
            if mask_secrets and field.secret and value:
                out[key] = _mask(str(value))
            else:
                out[key] = value
        return out

    def apply_config(self, values: Mapping[str, Any]) -> tuple[list[str], dict[str, str]]:
        """就地应用一批配置。返回 (已生效的键, 被拒绝的键->原因)。"""
        applied: list[str] = []
        rejected: dict[str, str] = {}

        for key, raw in values.items():
            field = CONFIG_FIELDS.get(key)
            if field is None:
                rejected[key] = "未知配置项"
                continue
            # 密钥留空 = 不改（前端不可能回显明文，所以空值必须被当成"未修改"）
            if field.secret and (raw is None or raw == ""):
                continue
            try:
                value = _coerce(field, raw)
                if key == "voice_hint_terms":
                    from app.companion.voice_input import hint_terms
                    value = "、".join(hint_terms(value))
                if key == "companion_watch_title" and len(value) > 120:
                    raise ValueError("视频或游戏名称最多 120 字")
                if key == "timezone":
                    try:
                        ZoneInfo(value)
                    except ZoneInfoNotFoundError as exc:
                        raise ValueError("无法识别该 IANA 时区") from exc
                if key == "omni_reply_focus" and len(value) > 250:
                    raise ValueError("表达偏好最多 250 字")
                if key in {"voice_cloud_model", "omni_share_model", "sleep_reply_text", "asr_compute_type"} and not value:
                    raise ValueError("请输入内容")
                setattr(self, key, value)
                applied.append(key)
            except (TypeError, ValueError) as exc:
                rejected[key] = str(exc)

        if applied:
            self.ensure_dirs()
        return applied, rejected

    @property
    def restart_required_keys(self) -> tuple[str, ...]:
        return tuple(key for key, field in CONFIG_FIELDS.items() if field.restart)


def _coerce(field: ConfigField, raw: Any) -> Any:
    """把界面传来的值转成 Settings 字段能接受的类型。"""
    if raw is None:
        raise ValueError("值为空")

    match field.type:
        case "bool":
            if isinstance(raw, bool):
                return raw
            text = str(raw).strip().lower()
            return text in ("1", "true", "yes", "on", "是")
        case "number":
            value = int(float(str(raw).strip()))
            return _clamp(field, value)
        case "float":
            value = float(str(raw).strip())
            return _clamp(field, value)
        case "time":
            return _parse_time(raw)
        case "intlist":
            return _parse_int_list(raw if isinstance(raw, str) else ",".join(map(str, raw)))
        case "select":
            value = str(raw).strip()
            allowed = {option[0] for option in field.options}
            if allowed and value not in allowed:
                raise ValueError(f"只能是 {'/'.join(sorted(allowed))} 之一")
            return value
        case _:
            return str(raw).strip()


def _clamp(field: ConfigField, value: float) -> float | int:
    if not math.isfinite(value):
        raise ValueError("请输入有限数值")
    if field.key.startswith("companion_watch_") and field.type == "number":
        return int(max(field.minimum, min(field.maximum, value)))
    if field.minimum is not None and value < field.minimum:
        raise ValueError(f"不能小于 {field.minimum:g}")
    if field.maximum is not None and value > field.maximum:
        raise ValueError(f"不能大于 {field.maximum:g}")
    return value if field.type == "float" else int(value)


def _mask(secret: str) -> str:
    if len(secret) <= 8:
        return "•" * len(secret)
    return f"{secret[:4]}{'•' * 6}{secret[-4:]}"


@functools.lru_cache(maxsize=1)
def get_settings() -> Settings:
    settings = Settings()
    settings.ensure_dirs()
    return settings
