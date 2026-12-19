"""给后台核对提供可定位的用户原话，避免把模型/识图补充当成用户自述。"""
from __future__ import annotations

import json
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class Quote(BaseModel):
    model_config = ConfigDict(strict=True, extra='forbid')
    message_id: int = Field(gt=0)
    quote: str = Field(min_length=3, max_length=800)


def user_sources(db: Any, world: str, conversation: str, limit: int = 60) -> list[dict[str, Any]]:
    rows = db.query("SELECT id,content,iso,meta_json FROM messages WHERE world_id=? AND conversation_id=?"
                    " AND role='user' ORDER BY id DESC LIMIT ?", (world, conversation, limit))
    result = []
    for row in reversed(rows):
        try:
            metadata = json.loads(row['meta_json'] or '{}')
        except (ValueError, TypeError):
            metadata = {}
        text = str(metadata.get('raw_text', row['content'])) if isinstance(metadata, dict) else row['content']
        if text.strip() and text not in {'[图片]', '[非文字消息]'}:
            result.append({'message_id': row['id'], 'at': row['iso'], 'text': text[:3000]})
    return result


def verified_quotes(db: Any, world: str, conversation: str, evidence: list[Quote]) -> list[dict[str, Any]]:
    verified = []
    for quote in evidence:
        row = db.query_one("SELECT content,iso,meta_json FROM messages WHERE id=? AND world_id=?"
                           " AND conversation_id=? AND role='user'", (quote.message_id, world, conversation))
        if row is None:
            return []
        try:
            metadata = json.loads(row['meta_json'] or '{}')
        except (ValueError, TypeError):
            metadata = {}
        text = str(metadata.get('raw_text', row['content'])) if isinstance(metadata, dict) else row['content']
        if quote.quote not in text:
            return []
        verified.append({'message_id': quote.message_id, 'quote': quote.quote, 'at': row['iso'], 'text': text})
    return verified
