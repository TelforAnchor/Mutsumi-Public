"""Read-only meal and drink choices over current, attributed profile claims."""
import re

from app.memory.temporal import visible_for_prompt

# A narrowly supported first-person statement may contain a negative predicate.
# Do not relax factual() for arbitrary facts, summaries, residence or reminders.
_EXAMPLE = re.compile(r"举例|例如|比如|假[设如]|如果|要是|的话|扮演|假装|台词|转述|开玩笑|打比方|[「」“”\"？?]|你猜|猜测|可能|听说|他说|她说|朋友说|据说")
_SCOPE = re.compile(r"今天|今晚|今早|明天|昨天|上次|这次|这顿|这几天|最近|暂时|这回|偶尔|有时|以前|曾经|除非|只有|并非|不是|别记|不一定")
_PREF = re.compile(r"(?:我|他|用户|玩家)(?:平时|平常|一直|通常|一般|向来|现在|从来|其实|最|很)*"
                   r"(?P<neg>不再|从不|不)?(?P<verb>喜欢喝|喜欢吃|爱吃|爱喝|喜欢|吃|喝|爱)"
                   r"(?P<what>[\u4e00-\u9fffA-Za-z]{1,16}?)(?:了|的)?[。！!]*$")
_DRINK = re.compile(r"饮用|饮品|饮料|喝|咖啡|茶|果汁|汽水|牛奶|豆浆|可乐")
_MEAL = re.compile(r"食物|饮食|口味|忌口|食材|吃|菜品|过敏|主食|早餐|午餐|晚餐|辣味")
_NOT_CHOICE = re.compile(r"为什么|怎么会|原因|谁|原话|多少[元钱块]|花了|哪天|当时|之前|已经|吃过|喝过|吃了|喝了|"
                         r"你(?:平时|一般|想|喜欢|爱|要|会|觉得)*[吃喝]|你喜欢|给你|他|她|别人|朋友|同学|同事|爸|妈|孩子|"
                         r"不想|不要|不吃|不喝|不喜欢|改口|改了|改成|其实|换个|换一|推荐给")
_DRINK_CHOICE = re.compile(r"喝(?:一?点|些|杯|个)?(?:什[么麼]|啥|哪)|(?:买|带|点|选|挑).{0,6}(?:喝的?|饮[料品])|饮[料品].{0,4}(?:怎么选|推荐)|我.{0,3}喜欢喝")
_MEAL_CHOICE = re.compile(r"(?:我们|咱们|我|今天|今晚|早饭|午饭|晚饭|早餐|午餐|晚餐|中午|晚上|一起|^)(?:一会|想|要|可以|该|一起|去|平常|平时|喜欢|爱)*吃(?:一?点|点儿|些)?(?:什么|啥|哪)|(?:我|我们|咱们|帮我|一起).{0,5}(?:点菜|点餐|点外卖|选菜|挑菜|忌口)|(?:晚饭|午饭|早餐|晚餐|午餐|早饭)做什么")


def choice(text):
    if len(text) > 90 or _NOT_CHOICE.search(text) or re.search("比如|如果|假设|举例|上周|昨天|前天|那次", text):
        return ""
    if _DRINK_CHOICE.search(text):
        return "饮品"
    if re.fullmatch(r"(?:今晚|晚上|晚[餐饭])吃(?:点|些)?(?:什么|啥)[好呢啊呀？?。]*", text) or re.search(
            r"(?:帮我|给我|我们|咱们).{0,4}(?:推荐|挑|选|点).{0,5}(?:菜|外卖|晚餐|午餐|早餐|吃的)", text):
        return "用餐"
    if _MEAL_CHOICE.search(text) and re.search("我|咱们|一起|点菜|做什么", text):
        return "用餐"
    return ""


def stated(text, quote, claim):
    """True/False for a narrow preference, None for other claims."""
    c = _PREF.fullmatch(claim.strip())
    if not c or not (_DRINK.search(claim) or _MEAL.search(claim)):
        return None
    if _EXAMPLE.search(text) or _SCOPE.search(text):
        return False
    q = _PREF.fullmatch(quote.strip())
    if not q or not quote.startswith("我"):
        return False if not quote.startswith("我") else None
    if quote not in text or not any(part.strip(" ，,、…") == quote.strip("。！! ")
                                   for part in re.split(r"[。！!；;\n]", text)):
        return False
    if not q["neg"] and q["verb"] in ("吃", "喝"):
        return False
    return (bool(c["neg"]) == bool(q["neg"]) and c["what"] == q["what"]
            and c["verb"] == q["verb"] and not re.search(r"但|过|想|应该|不要|没|不|才怪|的时候", q["what"]))


def candidates(profile, cue=""):
    if hasattr(profile, "recognition_candidates"):
        return profile.recognition_candidates(cue)
    return profile.claims(status="confirmed", include_expired=True, limit=-1)


def applicable(item, now):
    return (item.category in {"stable", "relationship", "boundary"} and not item.dispute_score
            and not getattr(item, "context_key", "") and getattr(item, "subject_key", "") in ("", "user", "me")
            and visible_for_prompt(item, now) and len(item.text) <= 100)


def _grounded(item, profile, subject):
    """Quote the shortest direct statement. A purchase or one meal is not a preference."""
    from dataclasses import replace

    for evidence in profile.evidence_for(item.claim_id, 6):
        quote = evidence.evidence_quote
        if (evidence.evidence_kind != "explicit" or _EXAMPLE.search(quote)
                or re.search("以前|之前|不再|现在改|刚才|暂时|并非|不是|就这一次", quote)):
            continue
        for clause in re.split(r"[，,。；;！!\n]", quote):
            line = clause.strip(" …~～")
            if not line.startswith("我") or _SCOPE.search(line):
                continue
            match = _PREF.fullmatch(line)
            if match and stated(line, line, line):
                what = match["what"]
                if what not in item.text or bool(match["neg"]) != ("不" in item.text):
                    continue
            elif not re.fullmatch(r"我是[一-龥]{1,6}(?:派|党|主义者|爱好者)", line) or line[2:] not in item.text:
                continue
            if subject == "饮品" and not _DRINK.search(line):
                continue
            if subject == "用餐" and (_DRINK.search(line) or not _MEAL.search(item.slot_key + line)):
                continue
            return replace(item, text="他" + line[1:])


def choices(stack, subject, now, *, cue=""):
    """Keep independent choices, never choose sides on the same disputed object."""
    if not subject or not hasattr(getattr(stack, "profile", None), "evidence_for"):
        return []
    matches = {}
    signs = {}
    for item in candidates(stack.profile):
        if not applicable(item, now) or item.category == "relationship" or _EXAMPLE.search(item.text):
            continue
        text = item.text
        if re.search(r"朋友|同学|家人|父母|爸爸|妈妈|她|据说|猜|似乎|未必|别人|我们", text):
            continue
        topic = item.slot_key + " " + text
        if subject == "饮品" and not _DRINK.search(topic):
            continue
        if subject == "用餐" and (not _MEAL.search(topic) or _DRINK.search(text)):
            continue
        if not (item.pinned or item.confirmed_reason == "explicit_user_statement"):
            continue
        if matched := _grounded(item, stack.profile, subject):
            parsed = _PREF.fullmatch(matched.text)
            name = parsed["what"] if parsed else matched.text
            negative = bool(parsed and parsed["neg"])
            signs.setdefault(name, set()).add(negative)
            matches.setdefault((name, negative), matched)
    safe = [(name, neg, row) for (name, neg), row in matches.items() if len(signs[name]) == 1]
    safe.sort(key=lambda entry: (entry[0] in cue, entry[1], entry[2].pinned, entry[2].last_seen), reverse=True)
    return [entry[2] for entry in safe]


def select(stack, subject, now):
    items = choices(stack, subject, now)
    return items[0] if len(items) == 1 else None


def named_choice(text):
    if len(text) > 60 or _NOT_CHOICE.search(text) or re.search(
            r"比如|如果|假设|举例|记得|后来|我(?:现在|其实|喜欢|爱|讨厌)|从什么时候|不再|为什么|怎么做|做法|价格", text):
        return ""
    if re.search(r"喝|饮[品料]", text):
        return "饮品"
    if re.search(r"吃|做道|做个|点个|来份|点份|要不要点|晚[餐饭]|午[餐饭]|早餐|推荐", text):
        return "用餐"
    return ""
