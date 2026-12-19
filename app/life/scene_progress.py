"""只有已经结束并记入生活记录的片段，才能成为下一次的前因。"""
import json
from datetime import timedelta

STORIES = {
    "classmate": (
        ("替同桌把滑下去的讲义推回去","将练习纸往中间推一点，方便邻座一起看"),
        (
            ("纸角刚好停在两张课桌中间。同桌拿铅笔点了点一道题，睦把自己的那页转过去，让两行算式正好并排。", "同桌看懂了她圈的那一步，在草稿边写了个小小的谢字。"),
            ("上次两人对过题，这回睦先把困住自己的地方指出来。她用指尖挡住答案，想听对方怎样走到那一步。", "原来两种写法只差一步省略。她在自己的本子上把那一步补全了。"),
            ("翻到前一次的草稿，她发现这回不用对照同桌的本子，也能把中间那一步讲清楚。", "这次她自己把话说完了。下课收本子时，那张写着谢字的草稿还夹在里面。"),
        ),
    ),
    "guitar": (
        ("核对一段分解和弦里最轻的那个音", "听同一段木吉他录音的第二遍", "辨认录音收尾时那一点弦响"),
        (
            ("她把耳朵凑近琴身。换指那一下，尾音里像夹进一粒沙，原速弹过去反倒听不真。", "记住了杂音出在哪两拍之间，原因还拿不准。"),
            ("上次圈起来的两拍又走到指下。这回她只让左手松一根手指，等弦的余音散尽再试。", "慢下来时找到了原因：上一根手指松早了一点。原速还没试。"),
            ("她先按上次找到的位置慢弹，再悄悄把节拍拨回原速。第二遍过去才敢抬头。", "原速连过了一遍，再试仍有一点涩。她在那两拍下面留了一条短线。"),
        ),
    ),
    "vine": (
        ("隔窗数黄瓜藤新伸出的卷须", "给种植记录补上昨天漏画的一片叶子", "隔窗看藤尖有没有攀上昨天绑的线"),
        (
            ("她隔着玻璃比了比两片叶子。靠下的那片只在边缘淡了一线，新叶仍是绿的。", "画下叶缘泛黄的位置，先留作对照，还说不准是什么原因。"),
            ("照着先前那张小图，她逐片看过去。那条黄边还在，要看的是它有没有越过原来那道叶脉。", "黄边没越过记号。她把日期添在图旁，决定再等一等。"),
            ("她把先前两次的记录并排放好，视线从老叶移到藤尖，才发现那里多展开了半片叶子。", "老叶没有变回绿，新展开的叶子颜色匀净。两件事她都记下了。"),
        ),
    ),
}


def recent_steps(db, before, days=10):
    rows = db.query(
        "SELECT at,details_json FROM life_events WHERE kind='schedule_ended' AND at>=? AND at<? ORDER BY at DESC,id DESC",
        ((before - timedelta(days=days)).isoformat(), before.isoformat()),
    )
    found = {}
    for row in rows:
        phase = json.loads(row["details_json"] or "{}").get("phase", {})
        key = phase.get("story")
        if key in STORIES and key not in found:
            found[key] = (phase, row["at"][:10])
    return found


def add_step(phase, previous, used):
    for key, (events, steps) in STORIES.items():
        if key in used or phase["event"] not in events:
            continue
        last, _ = previous.get(key, ({}, ""))
        index = int(last.get("story_step", -1)) + 1
        if index >= len(steps):
            continue
        experience, outcome = steps[index]
        phase.update(story=key, story_step=index, story_result=outcome,
                     experience=experience + phase["experience"],
                     result_text=outcome + phase["result_text"])
        used.add(key)


def recall(db, now, query, world_id):
    from app.life.time import local_time
    topics = {"guitar": ("吉他","练琴","和弦","杂音","换指"), "vine": ("黄瓜","叶子","叶缘","瓜藤","种植"),
              "classmate": ("同桌","讲义","那道题","草稿")}
    followup = any(w in query for w in ("后来","上次","昨天","那件事","怎么样了"))
    history = recent_steps(db, local_time(now) + timedelta(microseconds=1))
    matched = [key for key, words in topics.items() if any(w in query for w in words)]
    lines = []
    for key, (p, day) in history.items():
        # 同一分区里确实问过，并且提问早于这次新进展，才可承接为共同话题。
        asked = db.query_one(
            "SELECT 1 FROM (SELECT content FROM messages WHERE world_id=? AND role='user'"
            " AND substr(iso,1,10)>=? AND substr(iso,1,10)<? ORDER BY id DESC LIMIT 120)"
            " WHERE (" + " OR ".join("instr(content,?)>0" for _ in topics[key]) + ")"
            " AND (instr(content,'？') OR instr(content,'?') OR instr(content,'怎么样') OR instr(content,'了吗')) LIMIT 1",
            (world_id, (local_time(now).date()-timedelta(days=10)).isoformat(), day, *topics[key]),
        )
        if key in matched or (not matched and followup) or (not query and asked and day == local_time(now).date().isoformat()):
            note = "这个会话的人以前问起过相关话题。" if asked else ""
            lines.append(f"{day}，{p['event']}：{p['story_result']}{note}")
    return "\n".join(lines)
