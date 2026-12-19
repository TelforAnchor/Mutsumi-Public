"""Run natural association probes against a SQLite copy with the configured embedding API."""
import argparse
import asyncio
import logging
import shutil
from pathlib import Path
from tempfile import TemporaryDirectory

if __package__ in (None, ""):
    import sys

    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.bootstrap import load_runtime_settings
from app.companion.recollection import recollect
from app.config import Settings
from app.services import build
from clients.sync.replica import clone_db

RELATED = (
    ("那家店的抹茶甜品，和上次一样。", ("抹茶", "蛋糕")),
    ("上次说想听的那首，开头全是雨声。", ("雨声",)),
    ("又翻到我们去植物园拍的照片了。", ("植物园", "睡莲")),
)
UNRELATED = (
    "午饭吃了什么？", "中午吃的啥呀", "你午饭吃萝卜了吗？",
    "晚饭想吃什么？", "你现在在做什么？", "嗯，上次那件事后来怎么样？",
    "今天买了一盒抽纸，放在电脑旁。",
)


async def probe(stack, query, *, now, conversation):
    memory = await recollect(stack, query, now=now, conversation=conversation)
    if memory.mode == "association" and memory.anchor_ids:
        for recent in ({"recent_ids": set(memory.anchor_ids)}, {"recent_text": [memory.prompt()]}):
            repeat = await recollect(stack, query, now=now, conversation=conversation, **recent)
            assert not set(memory.anchor_ids).intersection(repeat.anchor_ids), query
    return memory


async def main(calibrate=False, replies=False):
    source = load_runtime_settings(Settings())
    with TemporaryDirectory(dir=Path("var").resolve()) as folder:
        settings = source.model_copy(update={"data_dir": Path(folder)})
        clone_db(source.db_path, settings.db_path)
        shutil.copyfile(source.data_dir / "owner-binding.json", settings.data_dir / "owner-binding.json")
        ctx = build(settings)
        owner = ctx.access.owner()
        stack = ctx.memory.for_world(owner.world_id)
        settings.companion_memory_mode = "hybrid"
        now = ctx.clock.now()
        try:
            if calibrate:
                for query in (*(q for q, _ in RELATED), *UNRELATED):
                    hit = await recollect(stack, query, now=now, conversation=owner.key)
                    print(query, hit.diagnostic(), flush=True)
                return

            for query, expected in RELATED:
                hit = await probe(stack, query, now=now, conversation=owner.key)
                assert hit.entries and any(term in hit.prompt() for term in expected), (query, hit)
                print("related", query, hit.refs, flush=True)
            for query in UNRELATED:
                hit = await probe(stack, query, now=now, conversation=owner.key)
                assert not hit.entries, (query, hit)
                print("skipped", query, flush=True)
            if replies:
                from app.companion import runtime
                from app.life.timeline import decision
                from app.llm.output import parse_reply

                now = ctx.clock.now().replace(hour=13, minute=10, second=0, microsecond=0)
                for query in (*UNRELATED[:2], RELATED[0][0]):
                    hit = await recollect(stack, query, now=now, conversation=owner.key)
                    with decision(stack, now):
                        context = ctx.persona.load().text + "\n" + stack.life_block(query=query)
                        if hit.prompt():
                            context += "\n" + hit.prompt()
                        result = await runtime.chat(ctx.models, [{"role":"system","content":context},
                                                    {"role":"user","content":query}], stack=stack,
                                                    conversation=owner.key, now=now, source_text=query, read_only=True,
                                                    memory_anchor_ids=hit.anchor_ids, memory_diagnostics=hit.diagnostic())
                    reply = parse_reply(result.text).text
                    assert reply.strip()
                    if not hit.entries:
                        assert "萝卜" not in reply, (query, reply)
                    print("reply", query, reply, result.total_tokens, flush=True)
        finally:
            await ctx.llm_client.close()
            await ctx.memory.stop()
            logging.shutdown()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--calibrate", action="store_true")
    parser.add_argument("--replies", action="store_true")
    args = parser.parse_args()
    asyncio.run(main(args.calibrate, args.replies))
