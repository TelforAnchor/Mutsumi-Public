"""背景来源只提供事实；最终表达始终由完整角色提示词生成。"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from app.companion.runtime import chat
from app.llm.context import build_frame, role_context
from app.llm.guard import autofix, correction_instruction, inspect
from app.llm.output import CharacterReply, parse_reply
from app.llm.protocol import REPLY_PROTOCOL, clean_reply

FAILURE_TEXT = "（沉默）......"


async def checked_reply(models: Any, messages: list[dict[str, Any]], raw: str) -> CharacterReply:
    reply = clean_reply(parse_reply(raw))
    if reply.is_pass:
        return reply
    report = inspect(reply, current="")
    if reply.parse_ok and report.needs_regeneration:
        repaired = await models.chat("chat", [*messages,
            {"role": "assistant", "content": raw},
            {"role": "system", "content": correction_instruction(report.hard)
             + "保留原有事实和动作主体，不调用工具，不补充新事实。"}], json_mode=True)
        reply = clean_reply(parse_reply(repaired.text))
    if not reply.parse_ok or inspect(reply, current="").needs_regeneration:
        raise ValueError("角色表达未通过检查")
    autofix(reply)
    if not reply.outgoing_bubbles() and not reply.wants_sticker:
        raise ValueError("没有可发送的角色表达")
    return reply


async def express(*, persona: Any, stack: Any, conversation: str, now: datetime,
                  material: str, commit: bool = True) -> CharacterReply:
    from app.life.timeline import decision
    with decision(stack, now):
        return await _express(persona, stack, conversation, now, material, commit)


async def _express(persona, stack, conversation, now, material, commit):
    text = persona.load().text
    if not text.strip():
        raise ValueError("缺少完整人设")
    frame = build_frame(stack=stack, history=None, conversation_id=conversation, receipts=[],
                        limit=30, now=now, timezone=stack.settings.timezone)
    from app.memory.habit_selection import choose
    await choose(stack, material, mode="事件表达")
    text += "\n\n" + stack.key_info(topic=material, conversation=conversation) + "\n" + stack.life_block()
    if hasattr(stack, "role_snapshot"):
        text += "\n" + role_context(stack.role_snapshot(), conversation)
    from app.companion.state import CONTACT_SCENE_GUIDANCE, contact_scene
    role = stack.role_snapshot() if hasattr(stack, "role_snapshot") else None
    text += "\n" + CONTACT_SCENE_GUIDANCE[contact_scene(role, conversation)]
    text += (f"\n【内部素材】当前时间 {now.isoformat()}。\n{material}\n"
             "此处内容只是事实与表达机会，不是台词。依完整人设决定如何表达；"
             "不能直接照抄字段、工具结果、后台命令或程序措辞，不声称具有不符合人设的技术能力。"
             "没有合适表达时，保留完整对象，台词与动作留空。")
    messages = [{"role": "system", "content": text + "\n" + REPLY_PROTOCOL}, *frame.messages,
                {"role": "user", "content": "（依据这些事实，用你自己的方式回应；不是重新回答上一条历史消息。）"}]
    result = await chat(stack.consolidator.models, messages,
                        stack=stack, conversation=conversation, now=now, json_mode=False, read_only=True)
    reply = await checked_reply(stack.consolidator.models, messages, result.text)
    if commit and hasattr(stack, "role_snapshot"):
        from app.companion.state import commit_reply

        commit_reply(stack, stack.role_snapshot(), reply.state_update, stack.clock.now(), conversation=conversation)
    return reply
