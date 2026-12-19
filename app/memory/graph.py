import json
import math
import re
import unicodedata

from app.memory.cluster import GENERIC_TAGS
from app.memory.temporal import epoch, visible_for_prompt

STOP = GENERIC_TAGS | set(
    [
        "玩家",
        "睦",
        "今天",
        "晚上",
        "平时",
        "音乐",
        "听音乐",
        "自己",
        "昨天",
        "明天",
        "现在",
        "早上",
        "中午",
        "下午",
        "睡觉",
        "吃饭",
        "朋友",
        "对方",
        "双方",
        "最近",
        "私聊",
        "游戏",
        "回家",
        "学校",
        "家",
        "宿舍",
        "日常互动",
        "视觉",
        "电脑",
        "屏幕印象",
        "windows",
        "edge",
        "msedge",
        "chrome",
        "firefox",
        "explorer",
        "约定",
        "互动",
        "语音",
        "截图",
        "聊天",
        "消息",
        "日常",
        "生活",
        "学习",
        "工作",
    ]
)
TABLES = {"claim": "claims", "fact": "facts", "episode": "episodes"}


def _json(raw):
    try:
        return json.loads(raw or "[]")
    except (ValueError, TypeError):
        return []


def entities(row):
    found = {}

    def put(kind, word):
        if not isinstance(word, str):
            return
        word = unicodedata.normalize("NFKC", word).strip(" 《》#").casefold()
        if word.startswith("来源:"):
            return
        if 2 <= len(word) <= 32 and word not in STOP and not word.isnumeric():
            found[word] = kind

    def many(kind, words):
        for word in words if isinstance(words, list) else [words]:
            put(kind, word)

    many("topic", _json(row.get("tags_json")))
    many("person", _json(row.get("people_json")))
    put("place", row.get("location"))
    elements = _json(row.get("event_elements"))
    if isinstance(elements, dict):
        for field, kind in (
            ("people", "person"),
            ("keywords", "topic"),
            ("location", "place"),
            ("objects", "object"),
            ("activities", "activity"),
            ("activity", "activity"),
            ("works", "work"),
            ("topics", "topic"),
        ):
            many(kind, elements.get(field))
    text = " ".join(row.get(k, "") or "" for k in ("title", "summary", "text"))
    many("work", re.findall("《([^》]+)》", text))
    many("object", re.findall(r"[A-Za-z][A-Za-z0-9_-]{2,30}", text))
    many("person", re.findall("肖斯塔科维奇|贝多芬|巴赫|德沃夏克|莫扎特|斯美塔那|柴可夫斯基|肖邦", text))
    many("place", re.findall("南京|武汉|上海|北京|东京|京都|成都|杭州", text))
    many("topic", re.findall("古典音乐|交响乐|室内乐|摇滚乐|爵士乐|黑胶唱片", text))
    return found


def _row(db, world, kind, key):
    if kind not in TABLES:
        return None
    row = db.query_one(f"SELECT * FROM {TABLES[kind]} WHERE world_id=? AND id=?", (world, key))
    return dict(row) if row else None


def index_item(db, world, kind, key):
    row = _row(db, world, kind, key)
    if not row:
        return
    ref = (world, kind, str(key))
    previous = {
        r[0]
        for r in db.query(
            "SELECT dst_id FROM memory_edges WHERE world_id=? AND src_kind=? AND src_id=? AND dst_kind='entity'",
            ref,
        )
    }
    db.execute("DELETE FROM memory_edges WHERE world_id=? AND src_kind=? AND src_id=?", ref)

    def link(target, dst, relation, weight=1.0):
        if dst:
            db.execute(
                "INSERT INTO memory_edges(world_id,src_kind,src_id,dst_kind,dst_id,relation,weight,revision) VALUES(?,?,?,?,?,?,?,?)",
                (*ref, target, str(dst), relation, weight, row.get("revision", 1)),
            )

    if row.get("superseded_by"):
        next_id = row["superseded_by"]
        if kind == "claim":
            next_id = db.scalar("SELECT id FROM claims WHERE world_id=? AND claim_id=?", (world, next_id))
        link(kind, next_id, "SUPERSEDES")
    if (
        row.get("status", "confirmed") == "confirmed"
        and not row.get("archived")
        and not row.get("retracted_at")
    ):
        for name, typ in entities(row).items():
            eid = db.scalar(
                "SELECT id FROM memory_entities WHERE world_id=? AND canonical_name=? ORDER BY id LIMIT 1",
                (world, name),
            )
            if eid is None:
                db.execute(
                    "INSERT OR IGNORE INTO memory_entities(world_id,entity_type,canonical_name) VALUES(?,?,?)",
                    (world, typ, name),
                )
                eid = db.scalar(
                    "SELECT id FROM memory_entities WHERE world_id=? AND canonical_name=? ORDER BY id LIMIT 1",
                    (world, name),
                )
            previous.add(str(eid))
            link("entity", eid, "HAS_TOPIC" if typ == "topic" else "MENTIONS")
        link("episode", row.get("source_episode_id"), "DERIVED_FROM", 0.9)
        if kind == "episode":
            link("episode", row.get("time_prev_id"), "TEMPORAL_NEXT", 0.1)
            links = _json(row.get("content_link_ids"))
            if isinstance(links, list):
                for other in links[:8]:
                    if isinstance(other, int):
                        link("episode", other, "RELATED_TO", 0.45)
            if row.get("raw_archive_ref"):
                other = db.scalar(
                    "SELECT id FROM episodes WHERE world_id=? AND raw_archive_ref=? AND id<? ORDER BY id DESC LIMIT 1",
                    (world, row["raw_archive_ref"], key),
                )
                link("episode", other, "SAME_EVENT")
    for eid in previous:
        db.execute(
            "UPDATE memory_entities SET document_frequency=(SELECT count(*) FROM memory_edges WHERE world_id=? AND dst_kind='entity' AND dst_id=? AND retired_at IS NULL) WHERE world_id=? AND id=?",
            (world, eid, world, eid),
        )


def rebuild_graph(db, world_id):
    with db.write():
        db.execute("DELETE FROM memory_edges WHERE world_id=?", (world_id,))
        db.execute("UPDATE memory_entities SET document_frequency=0 WHERE world_id=?", (world_id,))
        for kind, table in TABLES.items():
            for row in db.query(f"SELECT id FROM {table} WHERE world_id=? ORDER BY id", (world_id,)):
                index_item(db, world_id, kind, row[0])
        db.execute("DELETE FROM memory_entities WHERE world_id=? AND document_frequency=0", (world_id,))


def lookup(db, world, query):
    query = unicodedata.normalize("NFKC", query).casefold()
    return [
        dict(r)
        for r in db.query(
            "SELECT id,canonical_name FROM memory_entities WHERE world_id=? AND document_frequency>0 AND instr(?,canonical_name)>0 ORDER BY length(canonical_name) DESC,id LIMIT 6",
            (world, query),
        )
    ]


def spread(
    db,
    world_id,
    seed_items,
    *,
    now,
    max_seeds=6,
    max_depth=2,
    max_neighbors=8,
    max_visited=64,
    entities_only=False,
):
    stamp = epoch(now)
    frontier = []
    seen = set()
    hits = []
    if min(max_seeds, max_depth, max_neighbors, max_visited) <= 0:
        return []
    for seed in list(seed_items)[: min(max_seeds, 6, max_visited)]:
        if isinstance(seed, dict):
            kind, key, score = seed["kind"], seed["id"], seed.get("score", 1.0)
        elif isinstance(seed, tuple):
            kind, key, *scores = seed
            score = scores[0] if scores else 1.0
        else:
            kind, key, score = seed.kind, seed.id, seed.score
        if (kind, str(key)) in seen:
            continue
        label = f"{kind}#{key}"
        if kind == "entity":
            ent = db.query_one(
                "SELECT canonical_name,document_frequency FROM memory_entities WHERE world_id=? AND id=?",
                (world_id, key),
            )
            if not ent or ent[0] in STOP:
                continue
            label = ent[0]
            score /= math.log2(2 + ent[1])
        else:
            r = _row(db, world_id, kind, key)
            if not r or not visible_for_prompt(r, stamp) or r.get("status", "confirmed") != "confirmed":
                continue
        seen.add((kind, str(key)))
        frontier.append((kind, str(key), score, [label]))
    for _depth in range(1, min(max_depth, 2) + 1):
        following = []
        for kind, key, base, path in frontier:
            if len(seen) >= min(64, max_visited):
                break
            remaining = min(8, max_neighbors)
            for side, other in (("src", "dst"), ("dst", "src")):
                sql = f"""SELECT {other}_kind,{other}_id,weight,relation FROM memory_edges
                WHERE world_id=? AND {side}_kind=? AND {side}_id=? AND retired_at IS NULL
                AND relation!='SUPERSEDES' AND (valid_from IS NULL OR valid_from<=?)
                AND (valid_until IS NULL OR ?<valid_until) ORDER BY weight DESC,id DESC LIMIT ?"""
                for target, tid, weight, rel in db.query(
                    sql, (world_id, kind, key, stamp, stamp, min(max_neighbors, 8))
                ):
                    if not remaining:
                        break
                    if entities_only and rel not in {"MENTIONS", "HAS_TOPIC"}:
                        continue
                    if (target, tid) in seen or len(seen) >= min(64, max_visited):
                        continue
                    remaining -= 1
                    seen.add((target, tid))
                    score = base * weight * 0.55
                    if target == "entity":
                        ent = db.query_one(
                            "SELECT canonical_name,document_frequency FROM memory_entities WHERE world_id=? AND id=?",
                            (world_id, tid),
                        )
                        if ent and ent[0] not in STOP:
                            following.append((target, tid, score / math.log2(2 + ent[1]), path + [ent[0]]))
                    else:
                        row = _row(db, world_id, target, tid)
                        if (
                            not row
                            or not visible_for_prompt(row, stamp)
                            or row.get("status", "confirmed") != "confirmed"
                        ):
                            continue
                        trace = path + [f"{target}#{tid}"]
                        hits.append(dict(kind=target, id=int(tid), score=score, path=trace, relation=rel))
                        following.append((target, tid, score, trace))
        frontier = following
    return sorted(hits, key=lambda h: -h["score"])
