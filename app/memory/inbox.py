"""接收日志不是第二份记忆：保留防抖/推理中尚未完成的原始文字。"""

from __future__ import annotations

import json
import uuid
from dataclasses import asdict
from datetime import datetime

from app.memory.db import Database
from app.memory.store import MemoryStore
from app.qq.models import ImageRef, IncomingMessage, Segment


class Inbox:
    def __init__(self, db: Database) -> None:
        self.db = db

    def receive(self, message: IncomingMessage, world_id: str) -> bool:
        if message.receipt_ids:
            return True
        identity = (
            f"{message.self_id}:{message.conversation_id}:{message.user_id}:{message.message_id}"
            if message.message_id > 0 else uuid.uuid4().hex
        )
        # 媒体只留类型和引用元数据，不持久化原图、音频或带鉴权的下载地址。
        metadata = {
            "source_message_id": message.message_id,
            "sender": message.user_id,
            "segment_types": [s.type for s in message.segments],
            "reply_to": message.reply_to,
            "source_epoch": message.timestamp if message.timestamp > 0 else datetime.now().timestamp(),
        }
        cursor = self.db.execute(
            "INSERT OR IGNORE INTO inbox(receipt_id,world_id,conversation_id,raw_text,metadata_json,"
            " received_at,state) VALUES(?,?,?,?,?,?,'pending')",
            (identity, world_id, message.conversation_id, message.text or "[非文字消息]",
             json.dumps(metadata, ensure_ascii=False), datetime.now().isoformat(timespec="seconds")),
        )
        if cursor.rowcount == 0:
            return False
        message.receipt_ids = [identity]
        return True

    def check_world(self, receipts: list[str], world_id: str) -> None:
        if not receipts:
            return
        marks = ",".join("?" for _ in receipts)
        worlds = self.db.query(f"SELECT world_id FROM inbox WHERE receipt_id IN ({marks})", receipts)
        if len(worlds) != len(receipts) or any(row["world_id"] != world_id for row in worlds):
            raise ValueError("接收后分区归属已改变，保留原输入等待处理")

    def defer_sleep(self, message: IncomingMessage, world_id: str) -> None:
        payload = asdict(message)
        payload.pop("raw")
        with self.db.write():
            self.db.execute(
                "INSERT OR IGNORE INTO sleeping_inputs(receipt_id,world_id,payload) VALUES(?,?,?)",
                (message.receipt_ids[0], world_id, json.dumps(payload, ensure_ascii=False)),
            )
            for receipt in message.receipt_ids:
                self.db.execute("UPDATE inbox SET state='sleeping' WHERE receipt_id=?", (receipt,))

    def sleeping(self, world_id: str):
        for row in self.db.query(
            "SELECT receipt_id,payload FROM sleeping_inputs WHERE world_id=? ORDER BY id LIMIT 20",
            (world_id,),
        ):
            data = json.loads(row["payload"])
            data["segments"] = [Segment(**part) for part in data["segments"]]
            data["images"] = [ImageRef(**part) for part in data["images"]]
            yield row["receipt_id"], IncomingMessage(**data)

    def finish_sleep(self, receipt_id: str) -> None:
        self.db.execute("DELETE FROM sleeping_inputs WHERE receipt_id=?", (receipt_id,))

    def record_user(self, message: IncomingMessage, store: MemoryStore, content: str) -> int:
        if message.stored_user_id is not None:
            return message.stored_user_id
        self.check_world(message.receipt_ids, store.world_id)
        with self.db.write():
            rows = []
            if message.receipt_ids:
                marks = ",".join("?" for _ in message.receipt_ids)
                rows = self.db.query(
                    f"SELECT message_id FROM inbox WHERE world_id=? AND receipt_id IN ({marks})",
                    [store.world_id, *message.receipt_ids],
                )
            existing = next((int(r["message_id"]) for r in rows if r["message_id"]), None)
            if existing is not None:
                message.stored_user_id = existing
                return existing
            user_id = store.add_message(
                message.conversation_id, "user", content, name=message.sender_name,
                onebot_msg_id=message.message_id or None,
                meta={"receipt_ids": message.receipt_ids, "raw_text": message.text, **message.companion_meta},
            )
            for receipt in message.receipt_ids:
                self.db.execute(
                    "UPDATE inbox SET message_id=?,state='processing' WHERE receipt_id=? AND world_id=?",
                    (user_id, receipt, store.world_id),
                )
            from app.companion.affairs import bind_message
            bind_message(self.db, store.world_id, message.conversation_id, message.message_id, user_id, content)
            message.stored_user_id = user_id
            return user_id

    def finish(self, receipt_ids: list[str], state: str, *, erase: bool = False) -> None:
        if state not in {"complete", "failed", "interrupted", "ignored", "silent"}:
            raise ValueError("invalid inbox state")
        with self.db.write():
            for receipt in receipt_ids:
                self.db.execute(
                    "UPDATE inbox SET state=?,raw_text=CASE WHEN ? THEN '' ELSE raw_text END"
                    " WHERE receipt_id=?", (state, int(erase), receipt),
                )

    def interrupt_unfinished(self) -> int:
        return self.db.execute(
            "UPDATE inbox SET state='interrupted' WHERE state IN ('pending','processing')"
        ).rowcount
