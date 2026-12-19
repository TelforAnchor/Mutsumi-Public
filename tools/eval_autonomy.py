"""Compare configured chat models using a consistent private database copy. No delivery or scheduler."""
import asyncio
import json
import logging
import shutil
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.bootstrap import load_runtime_settings
from app.companion import runtime
from app.companion.recollection import recollect
from app.config import Settings
from app.life.timeline import decision
from app.services import build

CASES = ("午饭吃了什么？", "我之前想听那首《斑马，斑马》，你练到哪里了？", "你就在饭桌前。来吃饭吧。")

async def main():
    source = load_runtime_settings(Settings())
    rows = []
    with TemporaryDirectory() as folder:
        settings = source.model_copy(update={"data_dir": Path(folder)})
        assert settings.db_path.resolve().is_relative_to(Path(folder).resolve())
        with closing(sqlite3.connect(source.db_path.resolve().as_uri()+"?mode=ro", uri=True)) as src, closing(sqlite3.connect(settings.db_path)) as dst:
            src.backup(dst)
        binding = source.data_dir / "owner-binding.json"
        if binding.exists():
            shutil.copyfile(binding, settings.data_dir / binding.name)
        ctx = build(settings)
        owner = ctx.access.owner()
        stack = ctx.memory.for_world(owner.world_id)
        try:
            scene_only = "--scene-only" in sys.argv
            focused = "--focused" in sys.argv or scene_only
            report = Path("var/autonomy-scene-private.json" if scene_only else
                          "var/autonomy-focused-private.json" if focused else "var/autonomy-trial-private.json")
            cases = CASES[2:] if scene_only else CASES[1:] if focused else CASES
            for mode in (("ondemand", "hybrid") if focused else ("legacy", "ondemand", "hybrid")):
                settings.companion_memory_mode = mode
                for query in cases:
                    hit = None
                    extra = ""
                    if mode == "legacy":
                        recall = await stack.recall(query, track_usage=False)
                        extra = stack.render_block(recall, track_usage=False)
                    now = ctx.clock.now().replace(hour=10 if query == CASES[2] else 13, minute=10, second=0, microsecond=0)
                    if query == CASES[2]:
                        day = now.date().isoformat()
                        classroom = {"date": day, "template_id": "eval-classroom", "phases": [
                            {"phase_id": "class", "start": "09:00", "end": "11:30", "location": "学校教室",
                             "event": "正在上课，翻看讲义", "is_free": False}
                        ]}
                        ctx.memory.db.execute(
                            "INSERT INTO life_day_plans(world_id,date,template_id,seed,plan_json,created_at,updated_at)"
                            " VALUES('default',?,'eval-classroom',1,?,'','') ON CONFLICT(world_id,date)"
                            " DO UPDATE SET template_id=excluded.template_id,plan_json=excluded.plan_json",
                            (day, json.dumps(classroom, ensure_ascii=False)),
                        )
                    with decision(stack, now):
                        role = stack.role_snapshot(now)
                        if mode == "hybrid":
                            hit = await recollect(stack, query, now=now, conversation=owner.key)
                            extra = hit.prompt()
                        messages = [{"role":"system","content":ctx.persona.load().text+"\n"+stack.life_block(query=query)+"\n"+extra},
                                    {"role":"user","content":query}]
                        result = await asyncio.wait_for(runtime.chat(ctx.models,messages,stack=stack,
                            conversation=owner.key, now=now, source_text=query, read_only=True,
                            memory_anchor_ids=hit.anchor_ids if hit else None,
                            memory_diagnostics=hit.diagnostic() if hit else None),150)
                    record = {"mode": mode,"query":query,"model":result.model,"reply":result.text,
                              "scene": role.public(),
                              "prompt_tokens":result.prompt_tokens,"completion_tokens":result.completion_tokens,
                              "model_ms":result.latency_ms}
                    rows.append(record)
                    report.write_text(json.dumps(rows,ensure_ascii=False,indent=2),"utf8")
                    print(mode,len(rows),result.total_tokens,flush=True)
        finally:
            await ctx.llm_client.close()
            await ctx.memory.stop()
            logging.shutdown()

if __name__=="__main__":
    asyncio.run(main())
