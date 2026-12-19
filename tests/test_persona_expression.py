from pathlib import Path
from types import SimpleNamespace

from app.companion.expression import checked_reply
from app.llm.client import ChatResult
from app.llm.output import parse_reply
from app.persona.expression import issues
from app.persona.loader import PersonaLoader


def test_repeated_style_hint_uses_delivered_speech_only():
    from app.persona.expression import repeated_style_hint

    line = {"role": "assistant", "content": "不是不想说，而是刚才没想好。"}
    assert not repeated_style_hint([line, {"role": "user", "content": line["content"]}])
    assert "先否定再转折" in repeated_style_hint([line, line])
    assert not repeated_style_hint([line, line] + [{"role": "assistant", "content": "嗯。"}] * 5)


def test_layered_prompt_has_style_once_and_choice_before_expression():
    bundle = PersonaLoader(Path("app/persona")).load()
    assert bundle.text.count(bundle.parts["style"]) == 1
    assert bundle.text.index("【理解与选择】") < bundle.text.index("【最终表达】")
    assert "后天相处规则" in bundle.text


def test_long_inner_thought_and_useful_details_are_allowed():
    reply = parse_reply('{"text":"……嗯。","inner_thought":"' + "想了很多。" * 60 + '"}')
    assert not issues(reply)
    long = parse_reply('{"text":"' + "具体细节。" * 40 + '"}')
    assert not issues(long)


async def test_expression_repair_is_only_called_for_drift_and_never_uses_tools():
    calls = []

    async def chat(slot, messages, **kwargs):
        calls.append((messages, kwargs))
        return ChatResult(text='{"text":"……知道了。"}')

    models = SimpleNamespace(chat=chat)
    original = '{"text":"……嗯。"}'
    await checked_reply(models, [{"role": "system", "content": "人设"}], original)
    assert not calls
    await checked_reply(models, [{"role": "system", "content": "人设"}],
                        '{"text":"记得喝水。记得休息。别太累。"}')
    assert len(calls) == 1 and "tools" not in calls[0][1]
