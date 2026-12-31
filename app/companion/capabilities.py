"""伴侣进程内的能力目录；同一契约用于向模型公布能力和运行时授权。"""

from __future__ import annotations

from dataclasses import dataclass
from functools import cached_property
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.companion.desk import Entry
from app.life.semantic_review import Review


class Arguments(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class TakePhoto(Arguments):
    shot_type: Literal["selfie", "portrait", "environment", "object_pov"]
    idea: str = Field(min_length=2, max_length=240)
    willing: bool = True

    @model_validator(mode="before")
    @classmethod
    def normalize_shot(cls, raw):
        """Repair unambiguous director variants only, before any chargeable operation."""
        if not isinstance(raw, dict):
            return raw
        data = raw.copy()
        for alias, field in (("shotType", "shot_type"), ("type", "shot_type"), ("willing?", "willing"),
                             ("description", "idea"), ("composition", "idea"), ("prompt", "idea")):
            if alias in data and field not in data:
                data[field] = data.pop(alias)
        # Authoritative scene facts are supplied by the runtime.
        for key in ("location", "time", "weather", "outfit", "mood"):
            data.pop(key, None)
        if isinstance(data.get("willing"), str) and data["willing"].strip().lower() in ("false", "true"):
            data["willing"] = data["willing"].strip().lower() == "true"
        if isinstance(data.get("idea"), str):
            data["idea"] = data["idea"].strip()[:240]
        shot = data.get("shot_type")
        if isinstance(shot, str):
            shot = shot.strip().lower()
            data["shot_type"] = {"自拍": "selfie", "人像": "portrait", "fixed": "portrait",
                                 "定时": "portrait", "环境": "environment", "scene": "environment",
                                 "物品": "object_pov", "object": "object_pov"}.get(shot, shot)
        if not shot and isinstance(data.get("idea"), str):
            idea = data["idea"]
            if any(k in idea for k in ("弹吉他", "练琴", "双手演奏", "固定机位", "出镜")):
                data["shot_type"] = "portrait"
            elif "自拍" in idea:
                data["shot_type"] = "selfie"
        return data


class Search(Arguments):
    query: str = Field(min_length=1, max_length=500)


class WebResearch(Arguments):
    intent: Literal["requested", "curious"] = "requested"
    query: str = Field(min_length=2, max_length=180, description="仅提炼公开主题或待核实的实践问题，省略私人聊天和身份信息")
    url: str = Field(default="", max_length=1500, description="他指定的公开网页，可留空让搜索选择来源")


class LifeRead(Arguments):
    day: str = ""
    calendar: Literal["", "寒假", "暑假", "假期", "校历"] = ""


class LifeDetail(Arguments):
    phase_id: str = Field(min_length=1, max_length=132, description="今天用时段编号，前六天用 YYYY-MM-DD/时段编号")
    detail: str = Field(min_length=2, max_length=120, description="本轮会原样说出口的关键短句")


class MealDetail(Arguments):
    phase_id: str = Field(min_length=1, max_length=120)
    detail: str = Field(min_length=2, max_length=100)


class Read(Arguments):
    kind: str = Field(pattern="^(fact|episode)$")
    id: int = Field(gt=0)
    offset: int = Field(default=0, ge=0)
    original: bool = Field(default=False, description="核对精确金额、原话或用户要求翻记录时，才展开原对话")


class Reminder(Arguments):
    at: str
    text: str = Field(min_length=1, max_length=200)
    quote: str = Field(min_length=3, max_length=500)


class CancelReminder(Arguments):
    id: int = Field(gt=0)
    quote: str = Field(min_length=2, max_length=500)


class Scene(Arguments):
    mode: str = Field(pattern="^(remote|together|uncertain)$")
    location: str = Field(max_length=120)
    quote: str = Field(min_length=2, max_length=500)
    expected_revision: int = Field(ge=0)
    objects: list[str] = Field(default_factory=list, max_length=12)
    ongoing_action: str = Field(default="", max_length=300)


class Intention(Arguments):
    at: str
    reason: str = Field(min_length=1, max_length=400)


class Followup(Intention):
    quote: str = Field(min_length=2, max_length=500)


class CancelFollowup(Arguments):
    id: int = Field(gt=0)
    quote: str = Field(min_length=2, max_length=500)


class Phase(Arguments):
    start: str
    end: str
    activity: str = Field(min_length=1, max_length=100)
    location: str = Field(max_length=100)


class DayPlan(Arguments):
    phases: list[Phase] = Field(min_length=1, max_length=12)


class LifeChange(Phase):
    phase_id: str = Field(min_length=1, max_length=120)
    expected_revision: str = Field(min_length=1)
    reason: str = Field(min_length=1, max_length=300)
    shared: bool = False
    quote: str = Field(default="", max_length=500)
    check_at: str = ""


class LifeFeeling(Arguments):
    phase_id: str
    expected_revision: str
    feeling: str = Field(min_length=1, max_length=30)
    reason: str = Field(min_length=1, max_length=300)
    intensity: int = Field(default=20, ge=1, le=40)
    outward_tone: Literal["安静一些", "轻快一些", "语气稍紧"] = "安静一些"


@dataclass(frozen=True)
class Capability:
    name: str
    model: type[BaseModel]
    effect: Literal["read", "write", "external"]
    description: str
    needs_input: bool = False

    def allowed(self, *, read_only: bool, has_input: bool) -> bool:
        return (not read_only or self.effect == "read") and (not self.needs_input or has_input)

    @cached_property
    def plan_spec(self):
        """Keep actual constraints in the director's single-pass tool list."""
        schema = self.definition["function"]["parameters"]
        def kind(prop):
            pattern = prop.get("pattern", "")
            if pattern.startswith("^(") and pattern.endswith(")$"):
                return pattern[2:-2].split("|")
            if "enum" in prop:
                return prop["enum"]
            if prop.get("type") == "array":
                return [kind(prop["items"])]
            if "$ref" in prop:
                return fields(schema["$defs"][prop["$ref"].split("/")[-1]])
            return prop.get("type", "value")
        def fields(model):
            return {k + ("" if k in model.get("required", []) else "?"): kind(v)
                    for k, v in model.get("properties", {}).items()}
        return {"purpose": self.description, "args": fields(schema)}

    @cached_property
    def definition(self):
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.model.model_json_schema(),
            },
        }


_CATALOG = (
    Capability(
        "take_photo", TakePhoto, "external",
        "面对面或线上都可拍一张此刻的照片。先按意愿、忙闲与场合判断，不想拍就自然拒绝，不调用。"
        "他想看照片或确有特别想分享的画面才拍，每轮至多一次。selfie 手持自拍，portrait 固定机位或他拍（如弹吉他），environment 周围环境，"
        "object_pov 眼前物件。idea 只写取景、物件和表情，时间地点、天气、衣着由系统提供。"
        "成功时照片随回复送达，失败就如实说没拍成或发不出；勿输出图片链接、编号或占位符。", True,
    ),
    Capability(
        "look_at_screen", Arguments, "external",
        "他本轮明确邀请你看电脑屏幕、看他打游戏，或在主世界请你陪他工作时，可看一帧电脑画面再回应。", True,
    ),
    Capability(
        "feel_life",
        LifeFeeling,
        "write",
        "针对当前实际生效的生活阶段，记录自己短时的感受，即使不向他开口也可以。先 current_life 读取版本，不改变长期关系，不把尚未回复解释成故意失约。",
    ),
    Capability(
        "adjust_life",
        LifeChange,
        "write",
        "先用 current_life 读取日程和 revision。依身份、兴趣或共同邀约调整一个自由阶段的此刻以后部分，可改为等他、先吃或做新活动。共同安排引用本轮原话，不据此声称他已到达。check_at 可设一次重新考虑时机，仍自行决定是否说话。时间带时区。",
    ),
    Capability(
        "remember_followup",
        Followup,
        "write",
        "他提到一件将有结果的具体事情，可记下一次稍后的自然关心；引用本轮原话。这不是明确到点提醒，不必必问，不因未回复反复追问。",
        needs_input=True,
    ),
    Capability(
        "close_followup",
        CancelFollowup,
        "write",
        "他已说到具体结果或不用再问时，引用本轮原话结束对应的一次性关心。",
        needs_input=True,
    ),
    Capability("recall", Search, "read", "回想过去的经历或上一轮谈到的事；在查询中保留日期和具体线索。"),
    Capability("read_study", Search, "read", "按主题关键词翻阅已读网页、精读截图的图面依据和个人理解，以及日程实践记录。时段末的观察不能证明方法有效。聊起读过或试过的事时可核对来源。"),
    Capability("manage_day", Entry, "write",
               "个人事务。明确计划可记todo，按要求提取资料只draft；委托提醒reminder、闹钟alarm、叫起床wake、倒计时timer。"
               "action=add/edit/done/cancel/list，变更已有事项须带id和revision，编辑提供完整事项，必须引用本轮原话quote，时间含时区。"
               "想留到以后查用thought。手机pending只是待他确认，不承诺闹钟已设置。", needs_input=True),
    Capability("research_web", WebResearch, "external",
               "他委托查用requested，自己因谈话好奇可立刻搜公开主题，用curious，或先问他、留念头、略过。"
               "只发脱离私人谈话也能理解的关键词。不必逢生词就查；若想告诉他，挑一个有意思的细节即可。"
               "以回执中的来源和时间为据，区分看过资料和亲身做过；查不到就如实说。"),
    Capability(
        "read_interest",
        Search,
        "external",
        "因自己的音乐或园艺兴趣阅读真实网页简介，保持有限理解并记录来源。",
    ),
    Capability(
        "read_memory",
        Read,
        "read",
        "用已提供的历史印象或 recall 返回的编号回想细节；original=true 时按页核对原始记录。",
    ),
    Capability(
        "current_life",
        LifeRead,
        "read",
        "今天明天查完整日程。远期 day 填 YYYY-MM-DD 查校历，calendar 查假期与例外。已有 working_card.school 时不重复查。",
    ),
    Capability(
        "remember_reminder",
        Reminder,
        "write",
        "他明确托你到点叫他时记下，必须引用本轮原话；成功后才能答应。时间含时区。普通提醒睡醒补发，明确要求准时或叫醒才打断睡眠。",
        needs_input=True,
    ),
    Capability(
        "cancel_reminder",
        CancelReminder,
        "write",
        "他明确说不用提醒时，引用原话取消对应约定。事项不明确先问。",
        needs_input=True,
    ),
    Capability(
        "remember_scene",
        Scene,
        "write",
        "根据实际环境与对话判断双方已经会合或分开时更新。邀约、假设和单方宣称先自行理解；引用本轮依据，先读取当前版本。",
        needs_input=True,
    ),
    Capability(
        "continue_later",
        Intention,
        "write",
        "保存自己的生活或关系意图，下次有意义的时刻再想起；不承接技术任务。",
    ),
    Capability(
        "next_contact",
        Intention,
        "write",
        "交谈后决定下一次自然想起他的时机，替换同一条联系主链，不是答应提醒，也不表示到时必须发消息。理由基于生活与性格，不对他说定时程序。",
        needs_input=True,
    ),
    Capability(
        "free_time",
        DayPlan,
        "write",
        "安排今天明天自由时间的练琴、园艺、阅读或休息；遵守已知上课与睡眠，具体经历仍待时间推进。",
    ),
    Capability(
        "update_agreement",
        Review,
        "write",
        "他明确说共同约定已完成或取消时，引用真实用户原话及事项版本更新；歧义先问。",
        needs_input=True,
    ),
)
TOOLS = {cap.name: cap for cap in _CATALOG}
TOOLS["remember_life_detail"] = Capability(
    "remember_life_detail", LifeDetail, "write",
    "被问到已开始的日常时段，沿已有事实展开琴弦款式、换盆、排练小节或午饭等细节，"
    "用本轮回复中的原句暂记，送达后确认。后续沿用已有回执，严禁编造未发生的事件或用户参与。",
    needs_input=True,
)
TOOLS["remember_meal"] = Capability(
    "remember_meal", MealDetail, "write",
    "当用户问起、你决定补写今天自己的一顿饭时，先 current_life 查今日已经开始的餐段和已有记录。"
    "没有记录才补写，使用对应餐段编号，写食物和少量细节。已有记录就沿用，不能据此说对方也在场。",
    needs_input=True,
)


def permitted(*, read_only: bool, has_input: bool):
    return {name: cap for name, cap in TOOLS.items() if cap.allowed(read_only=read_only, has_input=has_input)}
