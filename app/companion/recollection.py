"""按日期与线索回忆，逐层提供印象、细节与可核对的依据。"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from app.memory import text as memory_text
from app.memory.experience import MOBILE_RULES

GUIDANCE = (
    "当时的我只表示那一刻的主观感受，不代表他说过的话或现在的心情。合并时的回想属于后来的理解。按需回应，不必朗读。"
    "回忆是有日期的经历。可顺口提起最贴合的一两处，也可以只回应眼前的话。"
    "明确问到过去或追问细节时，先用已给的印象；需要多想一层可用 recall 或 read_memory。"
    "read_memory 默认提供记忆里的细节。随口问金额先凭印象回答，可以记不清。"
    "他明确请你翻记录、小票或核对原话时，使用 read_memory 的 original=true，即使刚才已经谈过。"
    "读到原记录才可以说查到了。没有对应记录时，回答记不清，不给猜测或大概数字。"
    "他已经给出日期就不必再问一次。用自己的话说已知细节，别添口味、动作、对话或其它画面。"
    "别挪用相邻日期或相似经历填空。"
    "区分自己经历、他讲过的经历和预定活动；日历上的节日、星期或活动名称不能证明实际发生。"
)

_DATE = re.compile(
    r"(?P<iso>\d{4}-\d{2}-\d{2})|(?P<md>(?:去年|前年|今年|\d{4}年)?\d{1,2}月\d{1,2}[日号])|"
    r"(?P<day>大前天|前天|昨[天晚]|昨日)|(?P<week>(?:上上|上|本|这)(?:周|星期|礼拜)(?:[一二三四五六日天末]|[1-7])?)|"
    r"(?P<month>上个?月|本月|这个月)|(?P<ago>[1-9]\d?天前)"
)
_PAST = re.compile(r"记不?记得|还记得|想不?起来|上[回次]|那[次天年顿场趟]|当时|以前|曾经|之前|那时候|回忆|还记着|再翻到|又翻到")
_FOLLOW = re.compile(
    r"^(?:(?:嗯+|哦+|那|然后|还有|对了|所以|你记得|你还记得|顺便问一下|请|能不能)[，、。\s]*)*"
    r"(?:后来|然后呢|最后|还有呢|细节|具体|接着|当时|那(?:顿|次|场|天|趟|首|家)|"
    r"花了|多少钱|多少[块元]|在哪|什么[时候地方]|哪[一几]?[首个家段]|记得.*(?:钱|价格|票价)|"
    r"翻[一下翻]*|查[一下]*|原[话文]|再想[想一下]*)"
)
_NAMED_FOLLOW = re.compile(
    r"^那[本张件场家只首幅次顿个](?!花了|用了|当时|一共|到底|你|后来|具体|总共|要花|还记得)"
    r"([一-龥A-Za-z0-9]{2,12}?)(?:[，, ]*你)?(?:当时)?(?:花了|一共花了|要)?"
    r"(?:多少钱|什么价格|喜欢吗|怎么想的|什么感受|什么感觉)[呀呢啊？?。]*$"
)
_CHECK_ORIGINAL = re.compile(
    r"(?:翻|查|找|核对|确认|看[一看下]).{0,30}(?:原[话文]|记录|小票|账单|那张照片)|"
    r"原话.{0,8}(?:怎么说|是什么)|(?:当时|那时|之前).{0,5}(?:具体|到底)(?:怎么说|说了什么)|"
    r"^(?:那|请|帮我|麻烦你)*(?:翻一下|翻翻|查一下)(?:吧|好吗)?[。！？?!]*$"
)
_MEALS = {
    "早餐": ("早餐", "早饭", "早上"),
    "午餐": ("午餐", "午饭", "中午", "午间", "午休"),
    "晚餐": ("晚餐", "晚饭", "晚上", "晚间", "昨晚"),
}
_MEAL_QUESTION = re.compile(r"(?:吃|点了).{0,8}(?:什么|啥|哪[些个家])|(?:早餐|午饭|午餐|晚饭|晚餐|早饭).{0,10}(?:什么|啥|怎么样)")
_MEAL_RECORD = re.compile(r"吃了|一起吃|吃的是|吃完|尝了|点了|买了.{1,12}(?:饭|堡|面|鸡|菜|包)|早餐|午餐|午饭|晚餐|晚饭|吃饭|外卖")
_INCOMPLETE = re.compile(r"^(?:准备|计划|打算|想去|邀请|约好(?:明|后|周)|决定(?:明|后|周))|^(?:[“「《]?(?:一个|几条)?(?:提醒|日程|计划))")
_MONEY = re.compile(r"\d+(?:[.．]\d+)?\s*(?:元|块(?:钱|(?=$|[\s，。！？、；,.!?]|左右|多|整|就|了))|人民币)|[一二两三四五六七八九十百千零〇][一二两三四五六七八九十百千零〇]*\s*(?:元|块(?:钱|(?=$|[\s，。！？、；,.!?]|左右|多|整|就|了)))|[¥￥]\s*\d+")
_AMOUNT = re.compile(r"多少钱|多少[块元]|花了多少|票价|价格|金额|账单|人均|小票")
_SALIENT = re.compile(r"才(?:花|要)?|只(?:花|要)|居然|竟然|很便宜|特别贵|真便宜|真贵|没想到|反复提")
_NOISE_SOURCES = {"screen", "screen_auto"}
_GENERIC_CLUES = re.compile(
    r"昨天|昨晚|前天|上个?月|上[周星期]+[一二三四五六七日天]?|中午|午饭|午餐|早餐|晚饭|晚餐|早饭|"
    r"一起|好像|真的|一样|什么|怎么样|吃了|吃过|那个|这个|那件事|后来"
)

# Android runs independently during takeover. Keep the date and evidence rules in its synced policy.
MOBILE_POLICY = {
    **MOBILE_RULES,
    "guidance": GUIDANCE,
    "date": _DATE.pattern.replace("(?P<", "(?<"),
    "past": _PAST.pattern,
    "follow": _FOLLOW.pattern,
    "named_follow": _NAMED_FOLLOW.pattern,
    "meal_question": _MEAL_QUESTION.pattern,
    "meal_record": _MEAL_RECORD.pattern,
    "incomplete": _INCOMPLETE.pattern,
    "money": _MONEY.pattern,
    "amount": _AMOUNT.pattern,
    "check_original": _CHECK_ORIGINAL.pattern,
    "salient": _SALIENT.pattern,
    "generic": _GENERIC_CLUES.pattern,
    "meals": _MEALS,
}


def calendar_text(query: str) -> str:
    from app.life.plans import _cn_number

    def convert(match):
        return f"{_cn_number(match[1])}月{_cn_number(match[2])}日"

    return re.sub(r"([一二三四五六七八九十\d]{1,3})月([一二三四五六七八九十\d]{1,3})[日号]", convert,
                  re.sub(r"(上上|上|这|本)个周", r"\1周", query))


def date_range(query: str, today: date) -> tuple[date, date] | None:
    query = calendar_text(query)
    if re.search(r"那年(?:的)?\s*\d+月", query):
        return None
    match = _DATE.search(query)
    if not match:
        return None
    name, value = match.lastgroup, match.group()
    if name in {"iso", "md"}:
        try:
            if name == "iso":
                target = date.fromisoformat(value)
            else:
                numbers = [int(n) for n in re.findall(r"\d+", value)]
                year = numbers[0] if len(numbers) == 3 else today.year - {"去年": 1, "前年": 2}.get(value[:2], 0)
                target = date(year, *numbers[-2:])
                if "年" not in value and target > today:
                    target = target.replace(year=today.year - 1)
        except ValueError:
            return None
        return target, target
    if name in {"day", "ago"}:
        delta = {"大前天": 3, "前天": 2}.get(value, 1) if name == "day" else int(value[:-2])
        target = today - timedelta(days=delta)
        return target, target
    if name == "week":
        monday = today - timedelta(days=today.weekday())
        monday -= timedelta(weeks=2 if value.startswith("上上") else int(value.startswith("上")))
        if value.endswith("末"):
            return monday + timedelta(days=5), min(today, monday + timedelta(days=6))
        weekday = "一二三四五六日".find(value[-1].replace("天", "日"))
        if value[-1] in "1234567":
            weekday = int(value[-1]) - 1
        if weekday >= 0:
            day = monday + timedelta(days=weekday)
            return day, day
        return monday, min(today, monday + timedelta(days=6))
    first = today.replace(day=1)
    if value.startswith("上"):
        last = first - timedelta(days=1)
        return last.replace(day=1), last
    return first, today


def _clues(value: str) -> set[str]:
    from app.companion.autonomy import _terms

    return _terms(_GENERIC_CLUES.sub(" ", _PAST.sub(" ", _DATE.sub(" ", value))))


def _meal_slot(text: str) -> str:
    return next((name for name, terms in _MEALS.items() if any(term in text for term in terms)), "")


def meal_query(text: str) -> bool:
    return bool(_MEAL_QUESTION.search(text) or (_meal_slot(text) and _AMOUNT.search(text)))


def visible_meal(age: int, note: str, importance: float = 0) -> bool:
    return age >= 0 and (age <= 3 or importance >= 0.68 or bool(re.search(r"疯狂星期四|纪念|庆祝|第一次|难忘|特意|聚餐", note)))


def _is_followup(text: str) -> bool:
    from app.memory.experience import feeling_followup

    return feeling_followup(text) or bool(_FOLLOW.search(text)) and (len(text) <= 16 or bool(_AMOUNT.search(text) or _CHECK_ORIGINAL.search(text)))


def _continuation(text, episodes):
    # A discourse marker can also introduce a completely different subject.
    if meal_query(text) and not any(_MEAL_RECORD.search(e.title + " " + e.summary) for e in episodes):
        return False
    from app.memory.experience import feeling_followup

    if feeling_followup(text):
        return True
    rest = _FOLLOW.sub("", text)
    rest = _AMOUNT.sub("", rest)
    rest = re.sub(r"那[场次顿首天趟个张]|当时|当初|原话|怎么说|记录|多少|花了|到底|一共|有没有|还记得|呢|了吗|怎么样|然后|哪里|原文|还有|什么|具体|再想想|[了的吗呀啊吧呢嘛]", " ", rest)
    clues = _clues(rest)
    return not clues or any(len(clues & _clues(e.title + " " + e.summary + " " + " ".join(e.tags)))
                             >= max(1, len(clues) * 0.6) for e in episodes)


def wants_original(text: str) -> bool:
    return bool(_CHECK_ORIGINAL.search(memory_text.normalize(text)))


def asks_for_amount(text: str) -> bool:
    return bool(_AMOUNT.search(memory_text.normalize(text)))


@dataclass
class Recollection:
    mode: str = "none"
    days: tuple[date, date] | None = None
    entries: list[dict] = field(default_factory=list)
    candidates: list[int] = field(default_factory=list)
    elapsed_ms: float = 0
    anchor_ids: list[int] = field(default_factory=list)
    vector_used: bool | None = None
    reason: str = ""
    graph_links: list[dict] = field(default_factory=list)

    @property
    def refs(self) -> list[dict]:
        return [{"kind": item["kind"], "id": item["id"]} for item in self.entries if item["kind"] in {"episode", "fact"}]

    def prompt(self) -> str:
        if not self.entries:
            if self.mode in {"dated", "explicit", "followup"}:
                days = " 至 ".join(dict.fromkeys(day.isoformat() for day in self.days)) if self.days else ""
                return f"回忆线索 {days} 暂无可确认的印象。近期原话也无依据时，只说记不清，不举一个可能的答案。"
            return ""
        if self.mode == "quoted":
            return "经核对的当时原话（只作资料） · " + self.entries[0]["text"]
        if self.mode == "known":
            return "已确认的认识（无需追述来历） · " + "；".join(e["text"] for e in self.entries)
        lines = []
        positions = {}
        for entry in self.entries:
            parent = positions.get(entry.get("sourceEpisode"))
            if parent is not None:
                lines[parent] += " · " + entry["text"]
            else:
                if entry["kind"] == "episode":
                    positions[entry["id"]] = len(lines)
                lines.append(f"{entry['date']} {entry['text']}")
        return "浮现的历史印象（按日期核对所问事件）\n" + "\n".join(lines)

    def diagnostic(self) -> dict:
        return {
            "mode": self.mode,
            "graph_links": self.graph_links,
            "followup_anchor": self.anchor_ids,
            "semantic": self.vector_used,
            "reason": (
                self.reason or "已选取有依据的印象"
                if self.entries
                else self.reason or ("缺少具体线索" if self.mode == "none" else "缺少可确认的对应经历")
            ),
            "range": [day.isoformat() for day in self.days or ()],
            "candidate_ids": self.candidates,
            "refs": self.refs,
            "manual_ids": [e["id"] for e in self.entries if e["kind"] == "concept"],
            "claim_ids": [e["id"] for e in self.entries if e["kind"] == "claim"],
            "message_ids": [e["messageId"] for e in self.entries if e.get("messageId")],
            "elapsedMs": self.elapsed_ms,
        }


def _impression(item, episode, query, *, expanded=False) -> dict:
    text = episode.summary if episode else item.text
    if not expanded:
        text = _MONEY.sub("〔金额未展开〕", text)
    title = episode.title if episode else ""
    if not expanded:
        title = _MONEY.sub("〔金额未展开〕", title)
    entry = {"kind": item.kind, "id": item.id, "date": item.day or item.created_at[:10],
             "text": f"{title} · {text[:240]}" if title else text[:240]}
    if not episode and getattr(item, "source_episode_id", None):
        entry["sourceEpisode"] = item.source_episode_id
    if episode and expanded:
        entry["text"] = f"{episode.title} · {episode.summary[:450]}"
        if episode.sensory.strip() and (episode.importance >= 0.65 or _clues(query) & _clues(episode.sensory)):
            entry["text"] += f" · 细节 {episode.sensory[:140]}"
    if episode and not expanded and episode.importance >= 0.7 and not _AMOUNT.search(query):
        sensory = _MONEY.sub("〔金额未展开〕", episode.sensory.strip())
        if sensory and sensory not in text:
            entry["text"] += f" · 留下的细节 {sensory[:110]}"
    if episode and _AMOUNT.search(query) and not expanded:
        # 摘要中提及过金额不等于此刻记得。引人注意的金额才与印象一起浮现。
        snippets = [part for part in re.split(r"[。！？\n]", "。".join([episode.summary, *episode.quotes, episode.sensory]))
                    if _MONEY.search(part) and _SALIENT.search(part)]
        if snippets:
            entry["text"] += f" · 当时特别提到 {snippets[0][:140]}"
    return entry


def _related(first, second, dated_clues=()) -> bool:
    if first.day != second.day:
        return False
    shared = _clues(first.title) & _clues(second.title)
    # Several chapters of one dated outing can have different raw archives.
    if dated_clues and any(len(key) >= 3 and key in dated_clues for key in shared):
        return True
    if first.raw_archive_ref and first.raw_archive_ref == second.raw_archive_ref:
        return bool(shared or len(_clues(first.summary) & _clues(second.summary)) >= 8)
    return len(shared) >= 4 and (second.id in first.content_links or first.id in second.content_links)


def current_only(text):
    """Small acknowledgements and present-tense meal prompts carry no event cue."""
    text = text.strip()
    if _DATE.search(text) or _PAST.search(text) or wants_original(text):
        return False
    return bool(re.fullmatch(r"(?:嗯+|哦+|好[的呀啊啦]?|行[吧啊]?|知道了|谢谢)[。！？!…~～]*", text)
                or (meal_query(text) and not _clues(_GENERIC_CLUES.sub("", text).strip("今天咱们你我呢呀啊？?"))))


def _recognize(stack, cue, now):
    """A specific, established understanding can stand on its own without retelling an episode."""
    from app.memory.preferences import applicable, candidates

    if not 3 <= len(cue) <= 32 or not getattr(stack, "profile", None):
        return None
    hits = []
    for claim in candidates(stack.profile, cue):
        if not applicable(claim, now):
            continue
        if cue.casefold() in claim.text.casefold() or (len(claim.slot_key) >= 3 and claim.slot_key in cue):
            hits.append(claim)
    return hits[0] if len(hits) == 1 else None


def choice_memory(stack, text, now):
    from app.memory.cognition import matching
    from app.memory.preferences import choice, choices, named_choice, _PREF

    if (_DATE.search(text) or _PAST.search(text) or wants_original(text) or asks_for_amount(text)
            or re.search("为什么|原因|原话|多少钱|纠正|改口|别记|其实|例如|比如|假如|假设|以前|刚才|谁说", text)):
        return None
    topic = choice(text)
    # Current corrections and third-party choices must never be overruled by a standing note.
    if re.search(r"我(?:现在|今天|最近|这次|已经|以前|其实)*(?:不|没|改|想|喜欢|爱|讨厌)(?!吃什么|喝什么)|你(?:想|喜欢|爱|要|平时)*[吃喝]|给你|同事|同学|朋友|给别人|我妈|我爸", text):
        if not topic:
            return None
    manual = matching(stack, text, topic, "concept")
    subject = topic or named_choice(text)
    items = choices(stack, subject, now, cue=text)
    entries = [dict(kind="concept", id=m["key"], date="", text=m["text"]) for m in manual]
    for item in items:
        parsed = _PREF.fullmatch(item.text)
        if not topic and not (parsed and len(parsed["what"]) >= 2 and parsed["what"] in text):
            continue
        if parsed and any(parsed["what"] in m["text"] for m in manual):
            continue
        entries.append(dict(kind="claim", id=item.id, date="", text=item.text))
    if entries:
        return Recollection("known", entries=entries[:3], vector_used=False,
                            reason=(subject or "话题") + "与当前认识有关，仅提供结论，不推测原因")


def _preference_quote(stack, text, now, conversation):
    """Only return a contiguous quote traceable to a live message in this conversation."""
    from app.memory.preferences import select

    if not conversation or not re.search("原话|原句|当时怎么说", text):
        return
    subject = ("饮品" if re.search("喜欢喝|爱喝|饮品偏好|饮料偏好", text) else
               "用餐" if re.search("喜欢吃|爱吃|忌口|饮食偏好", text) else "")
    if not subject or re.search("别人|她|你喜欢|他说|朋友|昨天|那次|为什么|原因", text):
        return
    from app.memory.preferences import choices
    named = re.search(r"(?:喜欢|爱)(?:吃|喝)([一-龥A-Za-z]+?)(?:的|，|。|、|,|原话|原句|$)", text)
    if named and named[1] not in ("什么", "啥"):
        hits = [item for item in choices(stack, subject, now) if named[1] in item.text]
        item = hits[0] if len(hits) == 1 else None
    else:
        item = select(stack, subject, now)
    if not item:
        return
    for row in stack.db.query(
            "SELECT m.id,s.quote,m.iso FROM memory_sources s JOIN messages m "
            "ON m.id=s.message_id AND m.world_id=s.world_id "
            "WHERE s.kind='claim' AND s.world_id=? AND s.item_id=? AND m.conversation_id=? "
            "AND m.role='user' AND m.epoch<=? AND s.source_type='explicit' AND instr(m.content,s.quote)>0 "
            "ORDER BY m.id DESC", (stack.world_id, str(item.id), conversation, now.timestamp())):
        quote = row["quote"]
        if item.text[1:] in quote and quote.startswith("我") and len(quote) <= 100:
            return Recollection("quoted", entries=[dict(kind="claim", id=item.id, date=row["iso"][:10],
                                 messageId=row["id"], text=quote)], reason="已核对同一会话内的原话")


def _recent_anchor(stack, conversation: str, now: datetime) -> list[int]:
    row = stack.db.query_one(
        "SELECT epoch,meta_json FROM messages WHERE world_id=? AND conversation_id=? AND role='assistant'"
        " ORDER BY id DESC LIMIT 1", (stack.world_id, conversation),
    )
    if not row or not 0 <= now.timestamp() - row["epoch"] <= 1800:
        return []
    import json

    try:
        meta = json.loads(row["meta_json"] or "{}")
    except ValueError:
        return []
    if not isinstance(meta, dict):
        return []
    ids = meta.get("memory_anchor_ids", [])
    return [value for value in ids if type(value) is int and value > 0][:3] if isinstance(ids, list) else []


async def recollect(stack, query: str, *, now: datetime, conversation: str, deliberate: bool = False,
                    source_text: str = "", anchors=(), recent_ids=(), recent_text=(), proactive=False) -> Recollection:
    from app.config import recall_limits
    from app.memory.retrieval import CHARS_PER_TOKEN

    limits = recall_limits(getattr(stack, "settings", None), relevant=True, proactive=proactive)
    result = await _collect(stack, query, now=now, conversation=conversation, deliberate=deliberate,
                            source_text=source_text, anchors=anchors, recent_ids=recent_ids,
                            recent_text=recent_text, budget=limits["tokens"])
    from app.memory.summary_review import with_clarification

    remaining = limits["tokens"]
    slots = {"episode": limits["episodes"], "fact": limits["facts"]}
    kept = []
    seen = set()
    for entry in result.entries:
        key = (entry["kind"], entry["id"])
        if key in seen or any(parent["kind"] == "episode" and parent["id"] == entry.get("sourceEpisode")
                              and entry["text"] in parent["text"] for parent in kept):
            continue
        kind = entry["kind"]
        if entry.get("role") == "associated_detail" and (not kept or kept[0] is not result.entries[0]):
            continue
        target = entry["id"] if kind == "episode" else entry.get("sourceEpisode")
        if target and getattr(stack, "db", None):
            text = with_clarification(stack.db, stack.world_id, target, entry["text"])
            if not deliberate and text != entry["text"]:
                text = _MONEY.sub("〔金额未展开〕", text)
            entry["text"] = text
        cost = 4 + int(len(entry["date"] + " " + entry["text"]) / CHARS_PER_TOKEN)
        if slots.get(kind, 1) <= 0 or cost > remaining:
            continue
        kept.append(entry)
        seen.add(key)
        if kind in slots:
            slots[kind] -= 1
        remaining -= cost
    # Select by events first. An impression must never displace evidence.
    top = next((entry for entry in kept if entry["kind"] == "episode"), None)
    if top and remaining > 0 and getattr(stack, "store", None) is not None:
        from app.memory.experience import feeling_line

        episode = stack.store.get_episode(top["id"])
        if episode:
            note = feeling_line(episode.thoughts, source_text or query,
                                compressed=episode.compression_level, important=episode.importance >= .70,
                                detail=deliberate)
            if note and int(len(note) / CHARS_PER_TOKEN) + 1 <= remaining:
                top["text"] += note
    result.entries = kept
    result.graph_links = [e["graph_link"] for e in kept if "graph_link" in e]
    for e in kept:
        e.setdefault("role", "followup_anchor" if result.mode == "followup" else "primary_event")
    visible = {item["id"] for item in kept if item["kind"] == "episode"}
    result.anchor_ids = [eid for eid in result.anchor_ids if eid in visible]
    return result


async def _collect(stack, query, *, now, conversation, deliberate, source_text, anchors,
                   recent_ids, recent_text, budget):
    from app.memory.retrieval import RetrievedItem

    query = memory_text.normalize(query)[:500]
    query = calendar_text(query)
    date_query = calendar_text(source_text or query)
    days = date_range(date_query, now.date())
    if _DATE.search(date_query) and not days:
        return Recollection("dated")
    days = days or date_range(query, now.date())
    if not days and (original := _preference_quote(stack, date_query, now, conversation)):
        return original
    explicit = bool(_PAST.search(query))
    meal = meal_query(date_query) or meal_query(query)
    slot = _meal_slot(date_query) or _meal_slot(query)
    topic = re.sub(r"还记得|那[个场次件]|后来|今天|聊到了?|说过|说的|提过|当时|关于|怎么|哪些|事情|话题|[你我的了呢吗啊]", " ",
                   _GENERIC_CLUES.sub(" ", _DATE.sub(" ", query)))
    if not days and "今天" in date_query and re.search(r"聊过|聊到|说过|说的|提过|回顾|记得", date_query):
        days = (now.date(), now.date())
    topic = re.sub(r"^(?:还有|那)|颜色是什么|多少钱|具体|怎么样|价格|结果", " ", topic.strip())
    clues = _clues(topic)
    overview = bool(days and not meal and not clues and re.search(r"聊|说|发生|做了|记得|回顾", query))
    named = _NAMED_FOLLOW.fullmatch(date_query)
    followup = not days and (named or _is_followup(date_query) or bool(re.fullmatch(r"那?.{2,12}呢[？?]?", date_query)))
    ids = list(anchors) or (_recent_anchor(stack, conversation, now) if followup else [])
    switched_day = ""
    if followup and ids:
        episodes = [e for eid in dict.fromkeys(ids) if (e := stack.store.get_episode(eid))]
        if named:
            # A named follow-up can refer to a secondary anchor. Never borrow
            # the first memory's private impression for a different object.
            episodes = [e for e in episodes if named[1] in e.title or named[1] in e.summary]
        if episodes and (named or _continuation(date_query, episodes)):
            result = Recollection("followup", anchor_ids=[e.id for e in episodes])
            for episode in episodes:
                eid = episode.id
                item = RetrievedItem("episode", eid, episode.summary, episode.importance, episode.created_at, day=episode.day)
                result.entries.append(_impression(item, episode, date_query, expanded=deliberate))
            return result
        if episodes and clues:
            switched_day = episodes[0].day
            explicit = True
    if date_query and _DATE.search(date_query) and not days:
        return Recollection("dated")
    if not (days or explicit or followup or deliberate or wants_original(date_query) or asks_for_amount(date_query)):
        if selected := choice_memory(stack, date_query, now):
            return selected
    if not days and meal and not explicit and not _PAST.search(query) and not wants_original(query):
        return Recollection(reason="当下的用餐问题，不套用往事")
    # Short concrete cues may retrieve candidates. Require stronger evidence before inclusion.
    compact_cue = not deliberate and not days and len(clues) < 10
    cue = re.sub(r"^(?:你还|你|还)?记得|那[只个件张家]|今天|现在|我想|你说|怎么|[吗呢啊呀吧嘛的了嘿嗯哈\s，。？！、,.!?…]",
                 "", _GENERIC_CLUES.sub("", _PAST.sub("", query))).strip()
    if switched_day:
        cue = re.sub(r"^(?:还有|那)|[，。？！、,.!?…\s]", "", topic.strip())
    if not deliberate and not days and (not clues or (compact_cue and
            (len(cue) < 2 or cue in {"在干", "在做", "早安", "晚安", "你好", "知道", "喜欢", "可以", "没事", "好的", "谢谢", "知道啦"}))):
        return Recollection("explicit" if explicit else "none")
    if not (days or explicit or deliberate or meal or followup or wants_original(query) or asks_for_amount(query)):
        known = _recognize(stack, cue, now)
        if known:
            return Recollection("known", entries=[dict(kind="claim", id=known.id, date="", text=known.text)])
    if days and days[0] > now.date():
        return Recollection("dated", days)

    result = Recollection("dated" if days else "deliberate" if deliberate else "explicit" if explicit else "association", days)
    query = (topic.strip() if clues else "") or _DATE.sub(" ", query).strip() or query
    if days and meal and days[0] == days[1]:
        meals = []
        for name in ([slot] if slot else _MEALS):
            row = stack.db.query_one("SELECT id,note FROM life_events WHERE event_key=? AND kind='meal_detail' AND at<=?",
                                     (f"meal:{stack.world_id}:{days[0]}:{name}", now.isoformat()))
            if row and visible_meal((now.date() - days[0]).days, row["note"]):
                note = row["note"] if deliberate else _MONEY.sub("〔金额未展开〕", row["note"])
                meals.append({"kind": "meal", "id": row["id"], "date": days[0].isoformat(), "text": note})
        if meals:
            result.entries.extend(meals)
    if days and not meal and re.search("计划|打算|安排|约定", date_query):
        from app.memory.temporal import LOCAL, legacy_bounds, visible_for_prompt

        for row in stack.db.query(
            "SELECT * FROM claims WHERE world_id=? AND category='recent' AND status IN ('confirmed','superseded') ORDER BY id DESC",
            (stack.world_id,),
        ):
            if not visible_for_prompt(row, now, mode="historical"):
                continue
            bounds = dict(row) if row["event_at"] is not None else legacy_bounds(dict(row))
            if bounds.get("temporal_scope") != "commitment" or bounds.get("event_at") is None:
                continue
            event = datetime.fromtimestamp(bounds["event_at"], LOCAL).date()
            if days[0] <= event <= days[1]:
                result.entries.append(
                    dict(
                        kind="claim",
                        id=row["id"],
                        date=event.isoformat(),
                        text="当时的计划："
                        + (row["text"] if deliberate else _MONEY.sub("〔金额未展开〕", row["text"])),
                    )
                )
    if not days and not followup and not wants_original(date_query) and re.search("缘由|原因|为什么|最初|怎么知道|从什么时候", date_query):
        from app.memory.cognition import linked_episode
        if linked := linked_episode(stack, date_query, now):
            result.entries.append(linked)
            result.anchor_ids = [linked["id"]]
            result.reason = "按已关联的记忆包核对背景，未记录的原因仍未知"
            return result
    found = await stack.recall(
        query, budget_tokens=budget, track_usage=False, relevant=True, days=days, now=now
    )
    result.vector_used = found.debug.get("semantic")
    result.elapsed_ms = found.debug.get("elapsedMs", 0)
    result.candidates = [item.id for item in found.episodes]
    # A date range can contain both a proposed outing and the actual visit.
    event_query = bool(days and days[0] != days[1] and not meal and clues and not overview
                       and not re.search("约|计划|打算|准备|安排|商量|决定|说过|聊过|提过|想去", date_query))
    ranked = []
    for item in found.episodes:
        if item.source in _NOISE_SOURCES:
            continue
        episode = stack.store.get_episode(item.id)
        if not episode:
            continue
        text = f"{episode.title} {episode.summary} {' '.join(episode.tags)}"
        evidence = text + " " + episode.sensory + " " + " ".join(episode.quotes[:3])
        overlap = len(clues & _clues(evidence))
        title_overlap = len(clues & _clues(episode.title))
        semantic = item.components.get("semantic", 0)
        lexical = overview or overlap >= (1 if deliberate or days or explicit else 3)
        age = (now.date() - date.fromisoformat(episode.day)).days if _DATE.fullmatch(episode.day) else 0
        score = item.score + 0.012 * min(6, overlap)
        if (days or explicit or deliberate) and clues and not meal:
            score += 0.65 * overlap / len(clues)
        if switched_day and episode.day == switched_day and overlap:
            score += 0.05
        if days and not meal:
            score += 0.025 * min(3, title_overlap)
        if event_query:
            if re.search(r"约定|之约|约好|说好|约了|下周|明天|备选|计划|打算|想去|准备去|拉钩", episode.title):
                continue
            if title_overlap and re.search(r"照片|拍到|拍了|看见|看到|到达|走到|现场|进了|到了|拍的", episode.summary):
                score += .18
                if not re.search("路上|出发|途中|路口", date_query) and re.search("路上|出发|途中|路口", episode.summary[:70]):
                    score -= .12
        if days and meal:
            recorded_slot = _meal_slot(text) or _meal_slot(episode.time_of_day)
            if (slot and slot != recorded_slot) or not _MEAL_RECORD.search(text) or _INCOMPLETE.search(text):
                continue
            if not visible_meal(age, text, episode.importance):
                continue
            score += 0.12 * bool(slot and slot == recorded_slot)
        elif compact_cue:
            exact = cue.lower() in text.lower().replace("的", "")
            if _INCOMPLETE.search(text) or not (
                (exact and (len(cue) >= 3 or explicit or semantic >= 0.72))
                or (overlap >= 2 and semantic >= 0.65)
                or (semantic >= 0.80 and overlap)
            ):
                continue
            score += 0.10 * exact
        elif not lexical and semantic < (0.53 if explicit or deliberate or days else 0.70):
            continue
        if not compact_cue and not days and not deliberate and not explicit:
            detailed = overlap >= 6 and semantic >= 0.60 and item.score >= 0.57
            if not lexical or (semantic and semantic < 0.66 and not detailed):
                continue
        ranked.append((score, item, episode))
    ranked.sort(key=lambda hit: (hit[0], hit[1].id), reverse=True)

    if ranked:
        score, item, first = ranked[0]
        related = [hit for hit in ranked[1:] if _related(first, hit[2], clues if days and not meal else ())]
        competing = next((hit for hit in ranked[1:] if not _related(first, hit[2], clues if days and not meal else ())), None)
        markers = [first.title, *(part for part in re.split(r"[，。！？、；,:;\s]+", first.summary[:180]) if len(part) >= 6)]
        repeated = first.id in recent_ids or any(marker and marker in text for marker in markers for text in recent_text)
        ambiguous = not overview and competing and score - competing[0] < 0.023
        if ambiguous and not days and not explicit and len(cue) >= 4 and all(
                cue.casefold() in e.title.casefold() for e in (first, competing[2])):
            # The named topic is unambiguous even when several episodes mention it.
            ambiguous = False
        if ambiguous:
            result.reason = "多个不同事件相近，未自动选取"
        if repeated and not (days or explicit or deliberate):
            result.reason = "近期已经带入过这段往事"
        if deliberate or (not ambiguous and not (repeated and not (days or explicit))):
            selected = [ranked[0]]
            seen = {memory_text.fingerprint(first.summary)}
            for hit in related:
                key = memory_text.fingerprint(hit[2].summary)
                gap = .34 if event_query and hit[2].day == first.day else .13
                if key not in seen and score - hit[0] <= gap:
                    selected.append(hit)
                    seen.add(key)
                if len(selected) >= 3:
                    break
            if overview:
                selected = ranked[:4]
            elif deliberate and competing:
                selected.extend(hit for hit in ranked[1:] if hit not in selected and score - hit[0] <= 0.16)
            selected = selected[:1 if compact_cue or result.mode == "association" else 4]
            result.entries.extend(_impression(hit, episode, date_query, expanded=deliberate) for _, hit, episode in selected)
            if not ambiguous and all(_related(first, episode, clues if days and not meal else ()) for _, _, episode in selected[1:]):
                result.anchor_ids = [hit.id for _, hit, _ in selected]
    if deliberate or (not meal and (days or explicit or result.anchor_ids)):
        for item in found.facts:
            overlap = clues & _clues(item.text + " " + " ".join(item.tags))
            linked = item.source_episode_id in result.anchor_ids
            if event_query and not linked:
                if result.anchor_ids and item.day != result.entries[0]["date"]:
                    continue
                if re.search("约好|约定|想去|计划|准备去|打算|下周|明天", item.text):
                    continue
            if (overview or linked or len(overlap) >= max(1, len(clues) * .4)
                    or (deliberate and not days and item.components.get("semantic", 0) >= 0.57)):
                result.entries.append(_impression(item, None, query, expanded=deliberate))
    if (not days or event_query) and result.entries and result.entries[0]["kind"] == "episode":
        # Keep the primary event intact. Only verified paths can add another day.
        day = result.entries[0]["date"]
        result.entries = [e for e in result.entries if e["date"] == day]
        result.anchor_ids = [
            eid
            for eid in result.anchor_ids
            if any(e["kind"] == "episode" and e["id"] == eid for e in result.entries)
        ]
    if (
        not days
        and not meal
        and not followup
        and result.anchor_ids
        and not asks_for_amount(date_query)
        and not wants_original(date_query)
    ):
        _associate(stack, result, found, now, deliberate, recent_ids)
    return result


def _associate(stack, result, found, now, deliberate, recent_ids):
    from app.memory.graph import spread
    from app.memory.retrieval import RetrievedItem

    primary = result.anchor_ids[0]
    if not any(h["kind"] == "episode" and h["id"] == primary for h in found.debug.get("entities", [])):
        return
    day = result.entries[0]["date"]
    remaining = 2 if deliberate else 1
    for link in spread(stack.db, stack.world_id, [("episode", primary)], now=now, entities_only=True):
        if len(link["path"]) != 3 or link["relation"] not in {"HAS_TOPIC", "MENTIONS"}:
            continue
        key = link["id"]
        episode = None
        if link["kind"] == "episode":
            episode = stack.store.get_episode(key)
            if (
                not episode
                or key in recent_ids
                or episode.source in _NOISE_SOURCES
                or _INCOMPLETE.search(episode.summary)
            ):
                continue
            item = RetrievedItem(
                "episode", key, episode.summary, episode.importance, episode.created_at, day=episode.day
            )
        elif link["kind"] == "fact":
            row = stack.db.query_one(
                "SELECT *,coalesce(date(event_at,'unixepoch','+8 hours'),(SELECT day FROM episodes e WHERE e.id=facts.source_episode_id AND e.world_id=facts.world_id),substr(created_at,1,10)) AS event_day FROM facts WHERE world_id=? AND id=?",
                (stack.world_id, key),
            )
            if not row:
                continue
            item = RetrievedItem(
                "fact", key, row["text"], row["importance"], row["created_at"], day=row["event_day"],
                source_episode_id=row["source_episode_id"]
            )
        else:
            continue
        if not item.day or item.day == day or item.day > now.date().isoformat():
            continue
        entry = _impression(item, episode, "", expanded=deliberate)
        entry.update(
            role="associated_detail", graph_link=link, text="另一天的相关细节（不推断因果）：" + entry["text"]
        )
        result.entries.append(entry)
        remaining -= 1
        if not remaining:
            break


def record_recollection(stack, result: Recollection) -> None:
    for kind in ("episode", "fact"):
        ids = [ref["id"] for ref in result.refs if ref["kind"] == kind]
        if ids:
            stack.store.record_hits(kind, ids)
            stack.store.record_injected(kind, ids)
