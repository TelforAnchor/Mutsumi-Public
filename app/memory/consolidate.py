"""记忆归纳：把原始对话压缩成情景记忆、事实、以及画像断言。

这是长期记忆的引擎。每攒够 N 轮就压一次，原则有三条：

  1. **只记明确说过的事**。不推断人格、习惯、心理模式。这条直接照搬桌宠的
     「证据边界」约束——没有它，几周后记忆库里就全是模型自己编的东西。
  2. **每条事实/断言都要能回指原话**（evidenceQuote）。
  3. **猜测不能作为事实**。有原话依据但尚未确定的画像条目才进入候选池。
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from itertools import pairwise
from typing import Any

from app.core.clock import Clock
from app.core.logging import get_logger, perspective
from app.llm.client import LLMError
from app.llm.registry import ModelRegistry
from app.memory import experience
from app.memory import text as T
from app.memory.archive import batch_identity, write_raw_archive
from app.memory.profile import CATEGORY_LABELS, ProfileStore
from app.memory.state import StateStore
from app.memory.store import MemoryStore, StoredMessage, delivery_metadata

log = get_logger("memory.consolidate")

Embedder = Callable[[Sequence[str]], Awaitable[list[list[float]]]]

_JSON_FENCE = re.compile(r"```(?:json)?\s*(.*?)\s*```", re.DOTALL)

SYSTEM_PROMPT = """你是一个记忆整理器。你的唯一任务是把一段角色扮演对话压缩成结构化记忆。

【最重要的规则 —— 证据边界】
只能记录对话里**明确出现过的事实**。
- 只总结下方【对话记录】这一段里明确发生的事，严禁混入前几天或此前记忆包里的旧事件。
- 语音是否发出以实际交付标记为准。录音动作、发送意图或用户索要语音都不能证明语音发送成功；旧记录未标渠道时保留未知。
- 禁止推断人物的人格、习惯、心理模式、长期状态。
- 禁止把「这一次的行为」写成「他一贯如此」。
- 禁止补充对话里没有的信息。
- 受邀猜测、试探和她自己的观点不进 facts 或 claims。猜测没被证实就保持未知；被否定的猜测不可作为结论。

【关于两个人物】
- 若叶睦（Mutsumi）：说话的人。清冷、克制、话少。
- 玩家：和若叶睦对话的人。

【输出】只输出一个 JSON 对象，不要任何解释、不要 markdown 代码块。

{
  "episode": {
    "title": "一句话标题，不超过 20 字",
    "summary": "若叶睦第一人称写事情经过，保留谁说了什么、做了什么、后来怎样。区分亲历与转述、意图与完成。只写可核对的事，不代写感受。普通日常约50～100字，一般交流100～180字，重要经历180～300字，特别复杂时最多600字。材料少可以更短。",
    "userState": "玩家当时的状态（睡没睡、忙不忙、心情如何），没提到就留空字符串",
    "mutsumiState": "若叶睦当时的状态，一两句",
    "emotion": "这轮对话的整体情绪，一个词",
    "importance": 0.0 到 1.0 的小数，日常闲聊 0.3~0.5，有实质信息或情感浓度高 0.6~0.9,
    "tags": ["2 到 6 个短标签"],
    "event_elements": {"time": "这段对话的时间（如 2026-10-19 晚上）",
                       "location": "发生地点（线上私聊 / 月之森 / 家里）",
                       "people": ["玩家", "若叶睦"],
                       "keywords": ["2 到 6 个检索关键词"]},
    "quotes": ["玩家或若叶睦说过的原话，2 到 4 条，每条不超过 40 字，必须逐字来自对话"],
    "unresolved": ["当时没说完、约好要做、或悬着的事，0 到 2 条"],
    "sensory": "一个具体的环境或动作细节，例如「阳台上泥土是湿的」（没有就留空）",
    "auto_pin": false
  },
  "facts": [
    {"text": "一条原子事实，第三人称，带主语，例如「玩家说他下周三要交实习报告」",
     "messageId": 支撑该事实的原消息编号整数, "evidenceQuote": "该条消息里逐字出现的证据",
     "importance": 0.0 到 1.0,
     "tags": ["标签"]}
  ],
  "life_threads": [
    {"title": "学做饭"}
  ],
  "plans": [
    {"title": "这周把设计稿画完", "steps": ["找参考", "画草图", "上色"], "cadence_hours": 24}
  ],
  "life_notes": ["今天第一次做了番茄炒蛋，盐放多了"],
  "schedule_modifications": [
    {"at": "2026-10-21T16:30", "action": "查黄瓜追肥的方法", "location": "自己的房间"}
  ],
  "claims": [
    {"category": "stable|habit|recent|relationship|boundary",
     "slotKey": "槽位名，例如「作息」「实习安排」「称呼偏好」。同一类信息必须用同一个槽位名",
     "text": "断言内容，一句话",
     "evidenceQuote": "支撑这条断言的原话片段，必须来自上面的对话",
     "explicit": true 或 false}
  ]
}

表情包是表达线索。线上发图只说明发过这张图，不能当成现场动作。同处的图示只保留实际动作或表达的神态，不把夸张画面、衣物、道具或对方的反应当作事实。动作和配图合记一次，图示说明不作原话。
【叙述视角】
episode.summary 是我记下来的往事，叙述者就是若叶睦。只在这一栏里，用“我”称自己，用“他”称对方。
例如“他问我周末想去哪里。我说想去看展。” 不要用“玩家”“用户”“若叶睦”“睦”作叙述者或替代代词。
每个重要细节只写一次，保留原有的先后和否定。自然叙述，不用补上系统给的时间或写结语。
【字段要求】
- facts 最多 6 条。宁少勿滥，只留以后真的会用到的。
- claims 最多 4 条。只写关于「玩家」或「两人关系」的稳定信息，不要写闲聊内容。
- category 含义：stable=长期属性（职业、城市、爱好）；habit=习惯；recent=近期状态（会变的）；
  relationship=两人关系；boundary=不喜欢/不要提的事。
- explicit=true 表示玩家**原话明确说过**；由你归纳得出的一律 explicit=false。
- quotes 必须逐字摘抄，不许改写；宁可少写。
- 仅整理可核对的经过。mutsumiState 只记明确的处境和动作。内心感受由独立流程整理，不输出 thoughts，不将猜测填入事实或画像。
- auto_pin 只在「这条记忆以后一定会反复用到」时为 true（约定、重要日期、关键偏好）。
- 如果这段对话没有任何值得长期记住的内容，facts 和 claims 给空数组，episode 照样要给。
- plans：**只有玩家明确说出自己要做的事**才写（"这周把设计稿画完"）；steps 可空；
  这属于他的计划，不是她的生活线。没有就空数组。
- life_threads：**只有玩家明确要求或她自己决定长期做一件事**才写（如"你最近学做饭吧"）；
  没有就空数组。life_notes：这段对话里她真实做过的具体生活小事，最多 2 条，没有就空数组。
- schedule_modifications：只在需要给未来 7 天安排一件具体事时写（如"明天下午查资料"）；
  时间用 ISO 本地时间；没有就空数组。不要为了凑内容编造。
"""


@dataclass
class ConsolidationReport:
    ok: bool = False
    episode_id: int = 0
    messages_consumed: int = 0
    facts_new: int = 0
    facts_reinforced: int = 0
    claims_created: int = 0
    claims_superseded: int = 0
    claims_reinforced: int = 0
    candidates: int = 0
    titles: list[str] = field(default_factory=list)
    error: str = ""

    def summary_line(self) -> str:
        if not self.ok:
            return f"归纳失败: {self.error}"
        return (
            f"情景 +1，事实 新增{self.facts_new}/强化{self.facts_reinforced}，"
            f"画像 新建{self.claims_created}/取代{self.claims_superseded}/强化{self.claims_reinforced}，"
            f"候选{self.candidates}，消耗消息 {self.messages_consumed} 条"
        )


def select_consolidation_segment(
    messages: list[StoredMessage], *, min_messages: int, max_gap_hours: float = 4.0,
    now_epoch: float | None = None, window_minutes: float = 20.0, idle_minutes: float = 30.0,
    time_min_messages: int = 4, force: bool = False,
) -> list[StoredMessage]:
    """按最早的会话边界和时间窗切段，未闭合的短聊须等双方静默。"""
    if not messages:
        return []
    epochs = [m.epoch or datetime.fromisoformat(m.iso).timestamp() for m in messages]
    for i, (previous, current) in enumerate(pairwise(messages), 1):
        if previous.iso[:10] != current.iso[:10] or epochs[i] - epochs[i-1] >= max_gap_hours * 3600:
            return messages[:i]
    end = epochs[0] + window_minutes * 60
    if epochs[-1] >= end:
        count = next((i for i, at in enumerate(epochs) if at > end), len(messages))
        if count >= time_min_messages:
            return messages[:count]
    if force or len(messages) >= min_messages:
        return messages
    if (len(messages) >= time_min_messages and now_epoch is not None
            and now_epoch - epochs[-1] >= idle_minutes * 60
            and {"user", "assistant"} <= {m.role for m in messages}):
        return messages
    return []


class Consolidator:
    def __init__(
        self,
        *,
        store: MemoryStore,
        profile: ProfileStore,
        state: StateStore,
        models: ModelRegistry,
        clock: Clock,
        embedder: Embedder | None = None,
        messages_per_batch: int = 30,
        min_messages: int = 8,
        max_pinned_packets: int = 200,
        window_minutes: float = 20, idle_minutes: float = 30, time_min_messages: int = 4,
    ) -> None:
        self.store = store
        self.profile = profile
        self.state = state
        self.models = models
        self.clock = clock
        self.embedder = embedder
        self.messages_per_batch = messages_per_batch
        self.max_pinned_packets = max_pinned_packets
        self.min_messages = min_messages
        self.window_minutes = window_minutes
        self.idle_minutes = idle_minutes
        self.time_min_messages = time_min_messages
        self.last_report: ConsolidationReport | None = None
        self._retry_after = 0.0
        self.stats = {"runs": 0, "failures": 0, "episodes": 0, "facts": 0}

    # ------------------------------------------------------------------ public
    async def consolidate_pending(self, *, force: bool = False) -> ConsolidationReport | None:
        """把尚未归纳的消息压成记忆。返回 None 表示还不够攒一批。"""
        if not self.models.is_available("summarize"):
            log.debug("summarize 槽位未配置，跳过归纳")
            return None

        # 自动触发共享冷却；人工明确重试可绕过。错误状态仍返回给监测。
        if not force and time.monotonic() < self._retry_after:
            return self.last_report

        with self.store.db.write():
            pending = self.store.db.query_one(
                "SELECT source_ids,input_hash,batch_id FROM consolidation_batches WHERE world_id=? AND status='pending'"
                " ORDER BY rowid LIMIT 1", (self.store.world_id,),
            )
            if pending is not None:
                ids = json.loads(pending["source_ids"])
                marks = ",".join("?" for _ in ids)
                rows = self.store.db.query(
                    f"SELECT id,role,content,name,iso,epoch,meta_json FROM messages WHERE world_id=?"
                    f" AND id IN ({marks}) ORDER BY id", [self.store.world_id, *ids],
                )
                if len(rows) != len(ids):
                    raise RuntimeError("pending batch has missing source messages")
                batch = []
                for row in rows:
                    data = dict(row)
                    data['delivery'] = delivery_metadata(data.pop('meta_json'))
                    batch.append(StoredMessage(**data))
            else:
                raw = self.store.unconsolidated_messages(
                    limit=max(self.messages_per_batch + 1, self.min_messages, self.time_min_messages)
                )
                batch = select_consolidation_segment(
                    raw, min_messages=self.min_messages, force=force, now_epoch=self.clock.now().timestamp(),
                    window_minutes=self.window_minutes, idle_minutes=self.idle_minutes,
                    time_min_messages=self.time_min_messages,
                )[:self.messages_per_batch]
                if not batch:
                    return None
                identity = batch_identity(self.store.world_id, batch)
                self.store.db.execute(
                    "INSERT OR IGNORE INTO consolidation_batches(batch_id,world_id,source_ids,input_hash) VALUES(?,?,?,?)",
                    (identity, self.store.world_id, json.dumps([m.id for m in batch]), identity),
                )

        if pending is not None and batch_identity(self.store.world_id, batch) != pending["input_hash"]:
            self.store.db.execute("UPDATE consolidation_batches SET status='source_changed' WHERE batch_id=?",
                                  (pending["batch_id"],))
            report = ConsolidationReport(messages_consumed=len(batch), error="来源内容已变化，旧批次已保留并退出待处理")
            self._remember_report(report)
            return report

        report = ConsolidationReport(messages_consumed=len(batch))
        try:
            from app.memory.summary_review import plan_topics

            plan = await plan_topics(self.models, batch) if pending is None else None
            if plan and plan.get("cut"):
                batch = self._queue_topics(batch, plan["cut"])
                report.messages_consumed = len(batch)
            payload = await self._ask_model(batch)
        except Exception as exc:
            detail = exc.diagnostic() if isinstance(exc, LLMError) else str(exc)
            report.error = f"{type(exc).__name__}: {detail}"
            self.stats["failures"] += 1
            permanent = isinstance(exc, LLMError) and exc.status is not None and 400 <= exc.status < 500 and exc.status != 429
            self._remember_report(report, retry_seconds=600 if permanent else 60)
            log.warning("归纳调用失败: %s", report.error)
            perspective().record("记忆归纳失败", body=f"消息数: {len(batch)}", 错误=report.error)
            return report

        try:
            await self._persist(batch, payload, report, plan=plan)
        except Exception as exc:
            report.error = f"写入失败 {type(exc).__name__}: {exc}"
            self.stats["failures"] += 1
            self._remember_report(report, retry_seconds=60)
            log.exception("归纳结果写入失败")
            return report

        report.ok = True
        self.stats["runs"] += 1
        self._remember_report(report)
        perspective().record(
            "记忆归纳",
            body=report.summary_line(),
            **{"标题": " / ".join(report.titles[:3]), "消息区间": f"{batch[0].iso} ~ {batch[-1].iso}"},
        )
        return report

    def _queue_topics(self, batch, cut):
        """Replace the uncommitted window with two durable jobs before either can be archived."""
        world = self.store.world_id
        left, right = batch[:cut], batch[cut:]
        with self.store.db.write() as db:
            left_key = batch_identity(world, left)
            changed = db.execute(
                "UPDATE consolidation_batches SET batch_id=?, input_hash=?, source_ids=? "
                "WHERE batch_id=? AND world_id=? AND status='pending' AND episode_id IS NULL",
                (left_key, left_key, json.dumps([m.id for m in left]),
                 batch_identity(world, batch), world))
            if changed.rowcount != 1:
                raise ValueError("归纳窗口已变化，未拆分")
            key = batch_identity(world, right)
            db.execute("INSERT INTO consolidation_batches(batch_id,world_id,source_ids,input_hash) VALUES(?,?,?,?)",
                       (key, world, json.dumps([m.id for m in right]), key))
        return left

    def _remember_report(self, report: ConsolidationReport, *, retry_seconds: int = 0) -> None:
        self.last_report = report
        self._retry_after = time.monotonic() + retry_seconds
        key = f'consolidation:{self.store.world_id}:status'
        try:
            previous = json.loads(self.store.db.get_meta(key) or '{}')
        except (TypeError, ValueError):
            previous = {}
        if not isinstance(previous, dict):
            previous = {}
        stamp = self.clock.now().isoformat(timespec='seconds')
        status = {'ok': report.ok, 'error': report.error[:600], 'lastAttempt': stamp,
                  'lastSuccess': stamp if report.ok else previous.get('lastSuccess', ''),
                  'messagesConsumed': report.messages_consumed if report.ok else 0,
                  'episodeId': report.episode_id, 'retrySeconds': retry_seconds}
        self.store.db.set_meta(key, json.dumps(status, ensure_ascii=False))

    # ------------------------------------------------------------------ 调用
    async def _ask_model(self, batch: list[StoredMessage]) -> dict[str, Any]:
        transcript = self._format_transcript(batch)
        from app.memory.understanding import for_batch
        hint = self._temporal_hint(batch) + for_batch(self.store, batch)
        messages = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": f"{hint}\n\n【对话记录】\n{transcript}"},
        ]
        result = await self.models.chat("summarize", messages, json_mode=True, temperature=0.3)
        payload = _extract_json(result.text)
        payload["_writer"] = getattr(result, "model", "")
        return payload

    @staticmethod
    def _format_transcript(batch: list[StoredMessage]) -> str:
        lines: list[str] = []
        for message in batch:
            speaker = "玩家" if message.role == "user" else "若叶睦"
            stamp = message.iso[5:16].replace("T", " ")
            channel = message.delivery.get("actual_channel")
            delivered = f" [实际交付：{'语音转写' if channel == 'voice' else '文字'}]" if channel in {"voice", "text"} else ""
            lines.append(f"[#{message.id}][{stamp}]{delivered} {speaker}：{message.content}")
        return "\n".join(lines)

    def _temporal_hint(self, batch: list[StoredMessage]) -> str:
        first, last = batch[0], batch[-1]
        day = first.iso[:10]
        moment = self.clock.moment(datetime.fromisoformat(first.iso))
        return (
            f"这段对话发生在 {day}（{moment.weekday}，{moment.period}），"
            f"时间跨度到 {last.iso[11:16]}。"
        )

    def _persist_life(self, payload: dict[str, Any], iso: str, *, batch: list[StoredMessage] | None = None) -> None:
        """归档时顺手处理生活线/生活小事/未来安排；失败只记日志。"""
        from app.life.plan_lifecycle import apply_user_update, blocks_stale_plan, is_completed_statement
        from app.life.threads import add_plan as add_life_plan
        from app.life.threads import create_custom_thread, record_note

        try:
            moment = datetime.fromisoformat(iso)
        except (TypeError, ValueError):
            moment = datetime.now()
        try:
            for message in batch or []:
                if message.role == "user":
                    apply_user_update(self.store.db, self.store.world_id, message.content,
                                      source_ref=f"message:{message.id}", now=datetime.fromisoformat(message.iso))
            for item in payload.get("life_threads") or []:
                title = item.get("title") if isinstance(item, dict) else item
                if title:
                    create_custom_thread(self.store.db, str(title), now=moment)
            for note in payload.get("life_notes") or []:
                record_note(self.store.db, str(note), now=moment)
            for item in payload.get("plans") or []:
                if not isinstance(item, dict):
                    continue
                title = str(item.get("title") or "").strip()
                if not title:
                    continue
                if is_completed_statement(title) or title.startswith("陪玩家"):
                    continue
                if blocks_stale_plan(self.store.db, self.store.world_id, title):
                    continue
                from app.life.plans import add_plan as add_user_plan

                add_user_plan(
                    self.store.db,
                    self.store.world_id,
                    title,
                    steps=[str(step) for step in (item.get("steps") or [])],
                    cadence_hours=int(item.get("cadence_hours") or 24),
                    now=moment,
                )
            for item in payload.get("schedule_modifications") or []:
                if not isinstance(item, dict):
                    continue
                raw_at = str(item.get("at") or "").strip()
                action = str(item.get("action") or "").strip()
                if not raw_at or not action:
                    continue
                try:
                    when = datetime.fromisoformat(raw_at)
                except ValueError:
                    continue
                add_life_plan(
                    self.store.db,
                    when,
                    action,
                    location=str(item.get("location") or ""),
                    now=moment,
                    world_id=self.store.world_id,
                )
        except Exception:  # noqa: BLE001 - 生活线是附加内容，不该让归档失败
            log.warning("写入生活线/安排失败（记忆本身已保存）", exc_info=True)

    # ------------------------------------------------------------------ 写入
    async def _persist(
        self, batch: list[StoredMessage], payload: dict[str, Any], report: ConsolidationReport, *, plan=None
    ) -> None:
        episode_data = payload.get("episode") or {}
        fact_rows = payload.get("facts") or []
        claim_rows = payload.get("claims") or []

        first = batch[0]
        moment = self.clock.moment(datetime.fromisoformat(first.iso))
        day = first.iso[:10]

        title = T.truncate(str(episode_data.get("title") or "（无标题）"), 60)
        summary = T.truncate(str(episode_data.get("summary") or ""), 800)
        if not summary:
            summary = T.truncate("；".join(m.content for m in batch[-4:]), 400)

        from app.memory.summary_review import evidence_only, examine, persist_review, policy

        cfg = policy(self.models)
        review = await examine(self.models, batch, summary, payload, store=self.store, plan=plan)
        if review and review["status"] == "applied":
            summary = review["after"]

        # Keep an unverified draft out of the graph, profile, plans, vectors and private reflections.
        held = review and cfg["mode"] == "auto" and review["status"] in {"pending", "suggested"}
        if held:
            review.update(held=True, draftTitle=title)
            title = f"待核对话 · {first.iso[11:16]}"
            summary = evidence_only(batch, review)
            from app.memory.organize import digest
            review["protected"] = digest([title, T.normalize(summary)])
            episode_data = {"importance": 0.2}
            fact_rows, claim_rows, payload = [], [], {}
            thoughts = ""
        else:
            thoughts = await experience.compose(self.models, summary, experience.notes_for_batch(self.store, batch))

        # 先把文本攒起来，统一做一次 embedding（一次 API 调用而不是 N 次）
        if review:
            allowed = {(f["text"], f["quote"]) for i, f in enumerate(review["facts"])
                       if cfg["mode"] != "auto" or f"fact{i}" in review.get("supported", [])}
            fact_rows = [row for row in fact_rows[:8] if isinstance(row, dict)
                         and (str(row.get("text") or "").strip(), str(row.get("evidenceQuote") or "").strip()) in allowed]
        fact_rows = [row for row in fact_rows[:8] if isinstance(row, dict) and str(row.get("text") or "").strip()]
        embed_texts = [f"{title} {summary}", *(str(row["text"]) for row in fact_rows)]
        vectors = await self._embed(embed_texts)

        identity = batch_identity(self.store.world_id, batch)
        # 文件先发布、核验，再进入短数据库事务。失败时源消息不获得清理资格。
        archive_ref = write_raw_archive(self.store.db.path.parent, self.store.world_id, batch)
        archive_hash = hashlib.sha256((self.store.db.path.parent / archive_ref).read_bytes()).hexdigest()
        with self.store.db.write():
            existing = self.store.db.query_one(
                "SELECT episode_id FROM consolidation_batches WHERE batch_id=? AND status='complete'",
                (identity,),
            )
            if existing is not None:
                report.episode_id = int(existing["episode_id"])
                report.titles.append(title)
                self.store.mark_consolidated([m.id for m in batch])
                return
            self.store.db.execute(
                "INSERT OR IGNORE INTO consolidation_batches(batch_id,world_id,source_ids,input_hash)"
                " VALUES(?,?,?,?)",
                (identity, self.store.world_id, json.dumps([m.id for m in batch]), identity),
            )
            if review:
                ids = [m.id for m in batch]
                marks = ",".join("?" for _ in ids)
                rows = self.store.db.query(
                    f"SELECT id,role,content,name,iso,epoch,meta_json FROM messages WHERE world_id=?"
                    f" AND id IN ({marks}) ORDER BY id", [self.store.world_id, *ids],
                )
                current = [StoredMessage(r["id"], r["role"], r["content"], r["name"], r["iso"], r["epoch"],
                                         delivery_metadata(r["meta_json"])) for r in rows]
                if batch_identity(self.store.world_id, current) != identity:
                    raise ValueError("核验期间原话有变化，未提交旧批次")
                if policy(self.models) != cfg:
                    raise ValueError("核验设置已变化，将按最新设置重试")
            importance = _clamp(episode_data.get("importance"), 0.5)
            elements = episode_data.get("event_elements")
            episode_id = self.store.add_episode(
                day=day,
                time_of_day=moment.period,
                title=title,
                summary=summary,
                user_state=str(episode_data.get("userState") or ""),
                mutsumi_state=str(episode_data.get("mutsumiState") or ""),
                emotion=str(episode_data.get("emotion") or ""),
                importance=importance,
                tags=_as_str_list(episode_data.get("tags")),
                embedding=vectors[0] if vectors else None,
                thoughts=thoughts,
                people=_as_str_list(elements.get("people")) if isinstance(elements, dict) else [],
                event_elements=elements if isinstance(elements, dict) else {},
                location=str((elements or {}).get("location") or "") if isinstance(elements, dict) else "",
                quotes=[
                    q for q in _as_str_list(episode_data.get("quotes")) if any(q in m.content for m in batch)
                ][:4],
                unresolved=_as_str_list(episode_data.get("unresolved"))[:2],
                sensory=str(episode_data.get("sensory") or ""),
                raw_archive_ref=archive_ref,
                pinned=(
                    bool(episode_data.get("auto_pin"))
                    and importance >= 0.8
                    and self.store.count_pinned() < self.max_pinned_packets
                ),
            )
            if review:
                activate = (cfg["mode"] == "auto" and cfg["later"] and cfg["expertReady"]
                            and cfg["expert"] == review.get("expert") and cfg["model"] == review["model"])
                persist_review(self.store, episode_id, review, batch, activate_link=activate)
            self.stats["episodes"] += 1
            report.episode_id = episode_id
            report.titles.append(title)

            from app.memory.hygiene import explicit_statement, factual, unsupported_home
            from app.memory.preferences import stated

            original = "。".join(m.content for m in batch if m.role == "user")
            for vector_offset, row in enumerate(fact_rows, 1):
                text = str(row["text"]).strip()
                vector = vectors[vector_offset] if vectors and vector_offset < len(vectors) else None
                quote = str(row.get("evidenceQuote") or "").strip()
                if unsupported_home(text, original) or (quote and not factual(original, quote)):
                    continue
                if any(
                    word in text for word in ("搬家", "入住", "居住", "搬到", "同住", "同居", "住在")
                ) and not any(
                    factual(m.content, m.content) and any(word in m.content for word in ("搬", "住", "同居"))
                    for m in batch
                    if m.role == "user"
                ):
                    continue
                _, created = self.store.add_fact(
                    text,
                    importance=_clamp(row.get("importance"), 0.5),
                    tags=_as_str_list(row.get("tags")),
                    source_episode_id=episode_id,
                    embedding=vector,
                )
                if created:
                    report.facts_new += 1
                    self.stats["facts"] += 1
                else:
                    report.facts_reinforced += 1

            self._persist_life(payload, first.iso, batch=batch)

            batch_id = f"compression|{day}|{episode_id}"
            user_evidence = [m.content for m in batch if m.role == "user"]
            for i, row in enumerate(claim_rows[:6]):
                if review and cfg["mode"] == "auto" and f"claim{i}" not in review.get("supported", []):
                    continue
                if not isinstance(row, dict):
                    continue
                text = str(row.get("text") or "").strip()
                if not text:
                    continue
                category = str(row.get("category") or "stable").strip()
                if category not in CATEGORY_LABELS:
                    category = "stable"
                quote = str(row.get("evidenceQuote") or "").strip()
                if len(quote) < 4 or not any(quote in original for original in user_evidence):
                    continue
                message = next(m for m in batch if m.role == "user" and quote in m.content)
                preference = stated(message.content, quote, text) if category in ("stable", "boundary") else None
                if preference is False or unsupported_home(text, quote):
                    continue
                if preference is True:
                    explicit = row.get("explicit") is True
                else:
                    if not factual(message.content, quote):
                        continue
                    explicit = explicit_statement(row, message.content, quote)
                outcome = self.profile.upsert_claim(
                    message_id=message.id,
                    anchor_now=message.epoch,
                    category=category,
                    slot_key=str(row.get("slotKey") or "未分类"),
                    text=text,
                    evidence_quote=str(row.get("evidenceQuote") or ""),
                    evidence_kind="explicit" if explicit else "compression",
                    batch_id=batch_id,
                )
                if outcome.action == "created":
                    report.claims_created += 1
                elif outcome.action == "superseded":
                    report.claims_created += 1
                    report.claims_superseded += 1
                elif outcome.action in ("reinforced", "promoted"):
                    report.claims_reinforced += 1

                # 非明确来源的，额外进候选池攒强化次数
                if not explicit:
                    self.profile.add_candidate(
                        category=category,
                        text=text,
                        slot_key=str(row.get("slotKey") or "未分类"),
                        source="distillation",
                        message_id=message.id,
                        evidence=str(row.get("evidenceQuote") or ""),
                    )
                    report.candidates += 1

            self.store.mark_consolidated([message.id for message in batch])

            self.store.db.execute(
                "UPDATE consolidation_batches SET status='complete',episode_id=?,archive_ref=?,archive_hash=?"
                " WHERE batch_id=?", (episode_id, archive_ref, archive_hash, identity),
            )
            self.store.db.execute_many(
                "INSERT INTO archive_coverage(message_id,batch_id) VALUES(?,?)"
                " ON CONFLICT(message_id) DO UPDATE SET batch_id=excluded.batch_id",
                [(m.id, identity) for m in batch],
            )

    async def _embed(self, texts: list[str]) -> list[list[float]] | None:
        if self.embedder is None or not texts:
            return None
        try:
            return await self.embedder(texts)
        except Exception:
            log.warning("归纳结果向量化失败（记忆已保存，稍后可回填）", exc_info=True)
            return None

    # ------------------------------------------------------------------ 回填
    async def backfill_embeddings(self, *, limit: int = 200) -> int:
        """给还没有向量的记忆补上。embedding 槽位后配也能用。"""
        if self.embedder is None:
            return 0
        targets: list[tuple[str, int, str]] = []
        for row in self.store.db.query(
            "SELECT id, text FROM facts WHERE world_id = ? AND embedding IS NULL AND archived = 0 LIMIT ?",
            (self.store.world_id, limit),
        ):
            targets.append(("fact", int(row["id"]), row["text"]))
        for row in self.store.db.query(
            "SELECT id, title, summary FROM episodes WHERE world_id = ? AND embedding IS NULL LIMIT ?",
            (self.store.world_id, limit),
        ):
            targets.append(("episode", int(row["id"]), f"{row['title']} {row['summary']}"))

        if not targets:
            return 0

        filled = 0
        for start in range(0, len(targets), 16):
            chunk = targets[start : start + 16]
            vectors = await self._embed([item[2] for item in chunk])
            if not vectors:
                break
            for (kind, row_id, embedded_text), vector in zip(chunk, vectors, strict=False):
                from app.memory.store import vec_to_blob

                table = "facts" if kind == "fact" else "episodes"
                cursor = self.store.db.execute(
                    f"UPDATE {table} SET embedding = ? WHERE id = ? AND embedding IS NULL AND "
                    + ("text=?" if kind == "fact" else "title || ' ' || summary=?"),
                    (vec_to_blob(vector), row_id, embedded_text),
                )
                filled += cursor.rowcount
        if filled:
            self.store.db.bump_revision()
        return filled


# --------------------------------------------------------------------- helpers


def _extract_json(raw: str) -> dict[str, Any]:
    text = (raw or "").strip()
    fence = _JSON_FENCE.search(text)
    if fence:
        text = fence.group(1)
    start = text.find("{")
    if start < 0:
        raise ValueError("模型输出里没有 JSON 对象")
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
                return json.loads(text[start : index + 1])
    raise ValueError("模型输出的 JSON 不完整")


def _clamp(value: object, default: float) -> float:
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default
    return max(0.0, min(1.0, number))


def _as_str_list(value: object) -> list[str]:
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()][:8]
    if isinstance(value, str) and value.strip():
        return [part.strip() for part in value.split(",") if part.strip()][:8]
    return []
