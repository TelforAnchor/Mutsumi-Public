"""Offline paired replay; no production DB, credentials, model network or QQ.
Run: python -m tools.eval_mcp_transport [--json path]
The stdio peer implements only the MCP 2025-11-25 operations exercised here.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import statistics
import subprocess
import sys
import time
from contextlib import ExitStack
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from app.companion import capabilities, runtime
from app.llm.client import ChatResult
from app.memory.db import Database
from app.memory.retrieval import RetrievalResult, RetrievedItem
from app.memory.store import MemoryStore
from app.persona.loader import PersonaLoader

ROOT = Path(__file__).resolve().parents[1]
NOW = datetime.fromisoformat("2026-11-19T16:00:00+08:00")
VERSION = "2025-11-25"
EXECUTE = runtime.execute
CATALOG = capabilities.permitted
READ = ("read_memory", {"kind": "episode", "id": 1})
FIND = ("recall", {"query": "海蓝色拨片"})
QUOTE = "五点提醒我带谱夹"
REMIND = ("remember_reminder", {"at": "2026-11-19T17:00:00+08:00", "text": "带谱夹", "quote": QUOTE})
# Each step is a model tool call. The last model request is captured before returning a sentinel.
CASES = {
    "ordinary": ("今天的云很漂亮。", False, []),
    "memory": ("上次放进谱夹的拨片是什么颜色？", False, [FIND, READ]),
    "life": ("你现在在哪里？", False, [("current_life", {})]),
    "reminder": (QUOTE, False, [REMIND, REMIND, ("current_life", {})]),
    "proactive_readonly": ("", True, [("current_life", {}), REMIND]),
    "unknown_then_recall": ("还记得拨片吗？", False, [READ, FIND, READ]),
}


def packed(x):
    return json.dumps(x, ensure_ascii=False, separators=(",", ":"))


def fixture(path):
    db = Database(path)
    store = MemoryStore(db)
    eid = store.add_episode(
        day="2026-11-18",
        time_of_day="下午",
        title="谱夹",
        summary="一枚海蓝色拨片留在谱夹里。",
        packet_key="fixture-blue-pick",
    )
    db.execute("UPDATE episodes SET created_at=? WHERE id=?", ("2026-11-18T16:00:00+08:00", eid))
    # Fixed search eliminates embeddings / ranking variation. read_memory and reminder use real stores.
    stack = SimpleNamespace(db=db, store=store, world_id=store.world_id)
    attach_fixture_views(stack)
    return stack


def allowed(case):
    text, ro, _ = CASES[case]
    return CATALOG(read_only=ro, has_input=bool(text))


async def serve(case, db_path):
    stack = SimpleNamespace(db=Database(db_path))
    # The parent and server share this trial's SQLite database, like a single state authority.
    stack.store = MemoryStore(stack.db)
    stack.world_id = stack.store.world_id
    attach_fixture_views(stack)
    scope = allowed(case)
    text, ro, _ = CASES[case]
    refs = set()
    initialized = False
    try:
        for line in sys.stdin:
            req = json.loads(line)
            method = req["method"]
            params = req.get("params", {})
            if method == "notifications/initialized":
                initialized = True
                continue
            if method == "initialize":
                result = {
                    "protocolVersion": VERSION,
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "pet-eval", "version": "1"},
                }
            elif initialized and method == "tools/list":
                result = {
                    "tools": [
                        {
                            "name": s.name,
                            "description": s.description,
                            "inputSchema": s.definition["function"]["parameters"],
                        }
                        for s in scope.values()
                    ]
                }
            elif initialized and method == "tools/call" and params["name"] in scope:
                try:
                    data = await EXECUTE(
                        params["name"],
                        params["arguments"],
                        stack=stack,
                        conversation="private:fixture",
                        source="fixture",
                        source_text=text,
                        now=NOW,
                        read_only=ro,
                        memory_refs=refs,
                    )
                    result = {
                        "content": [
                            {"type": "text", "text": json.dumps(data, ensure_ascii=False, default=str)}
                        ],
                        "isError": False,
                    }
                except ValueError as e:
                    result = {"content": [{"type": "text", "text": str(e)}], "isError": True}
            else:
                raise ValueError("unexpected laboratory request")
            print(packed({"jsonrpc": "2.0", "id": req["id"], "result": result}), flush=True)
    finally:
        stack.db.close()


def attach_fixture_views(stack):
    async def recall(*args, **kwargs):
        row = stack.db.query_one("SELECT id,created_at FROM episodes LIMIT 1")
        return RetrievalResult(
            episodes=[RetrievedItem("episode", row["id"], "谱夹里有海蓝色拨片", 0.6, "2026-11-18")]
        )

    stack.recall = recall
    stack.life_block = lambda: "在琴房收琴谱"
    stack.habits_block = lambda: ""
    stack.render_block = lambda r, **kw: r.episodes[0].text


class Peer:
    def __init__(self, case, path):
        self.p = subprocess.Popen(
            [sys.executable, "-m", "tools.eval_mcp_transport", "--serve", case, str(path)],
            cwd=ROOT,
            env={**os.environ, "PYTHONIOENCODING": "utf-8"},
            encoding="utf-8",
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
        )
        self.n = 0

    def request(self, method, params):
        self.n += 1
        self.p.stdin.write(
            packed({"jsonrpc": "2.0", "id": self.n, "method": method, "params": params}) + "\n"
        )
        self.p.stdin.flush()
        r = json.loads(self.p.stdout.readline())
        assert r.get("jsonrpc") == "2.0" and r.get("id") == self.n and "result" in r
        return r["result"]

    def discover(self):
        r = self.request(
            "initialize",
            {
                "protocolVersion": VERSION,
                "clientInfo": {"name": "paired-host", "version": "1"},
                "capabilities": {},
            },
        )
        assert r["protocolVersion"] == VERSION and "tools" in r["capabilities"]
        self.p.stdin.write(packed({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n")
        self.p.stdin.flush()
        tools = self.request("tools/list", {})["tools"]
        return {
            t["name"]: SimpleNamespace(
                effect=capabilities.TOOLS[t["name"]].effect,
                definition={
                    "type": "function",
                    "function": {
                        "name": t["name"],
                        "description": t["description"],
                        "parameters": t["inputSchema"],
                    },
                },
            )
            for t in tools
        }

    async def execute(self, name, args, **kw):
        r = self.request("tools/call", {"name": name, "arguments": args})
        body = r["content"][0]["text"]
        if r["isError"]:
            raise ValueError(body)
        return json.loads(body)

    def close(self):
        self.p.stdin.close()
        try:
            self.p.wait(timeout=8)
        finally:
            if self.p.poll() is None:
                self.p.kill()
                self.p.wait()
            self.p.stdout.close()


class Capture:
    supports_tool_calls = True
    settings = SimpleNamespace(companion_enabled=True)

    def __init__(self, steps):
        self.steps = steps
        self.requests = []

    async def chat(self, slot, messages, **kw):
        i = len(self.requests)
        self.requests.append(packed({"slot": slot, "messages": messages, **kw}))
        if i == len(self.steps):
            return ChatResult(text="[PASS]")
        name, args = self.steps[i]
        return ChatResult(
            text="",
            tool_calls=[
                {"id": f"c{i}", "type": "function", "function": {"name": name, "arguments": packed(args)}}
            ],
        )


async def run_trial(path, case, mcp, persona, times, connections, scene_override=None):
    stack = fixture(path)
    peer = None
    models = Capture(CASES[case][2])
    text, ro, _ = CASES[case]
    try:
        with ExitStack() as ctx:
            if scene_override is not None:
                stack.life_block = lambda: scene_override
            if mcp:
                t = time.perf_counter()
                peer = Peer(case, path)
                ctx.callback(peer.close)
                catalog = peer.discover()
                connections.append((time.perf_counter() - t) * 1000)
                ctx.enter_context(patch.object(runtime, "permitted", lambda **kw: catalog))
                ctx.enter_context(patch.object(runtime, "execute", peer.execute))
            await runtime.chat(
                models,
                [
                    {"role": "system", "content": persona},
                    {"role": "user", "content": text or "判断要不要开口。"},
                ],
                stack=stack,
                conversation="private:fixture",
                now=NOW,
                source_text=text,
                source="fixture",
                read_only=ro,
            )
            trace = json.loads(stack.db.scalar("SELECT steps_json FROM companion_runs"))
            # Avoid measuring model sampling: same cheap, local read, 1 warmup + 40 samples.
            if case == "life" and scene_override is None:
                for i in range(41):
                    t = time.perf_counter_ns()
                    await (peer.execute if peer else EXECUTE)(
                        "current_life",
                        {},
                        stack=stack,
                        source="fixture",
                        source_text=text,
                        conversation="private:fixture",
                        now=NOW,
                        memory_refs=set(),
                    )
                    if i:
                        times.append((time.perf_counter_ns() - t) / 1e6)
            return (
                models.requests,
                [(s["tool"], s["ok"], s["cached"]) for s in trace],
                stack.db.scalar("SELECT COUNT(*) FROM reminders"),
            )
    finally:
        stack.db.close()


async def main(output):
    persona = PersonaLoader(ROOT / "app/persona").load().text
    rows = []
    times = [[], []]
    connections = []
    with TemporaryDirectory(prefix="pet-mcp-eval-") as temp:
        for case in CASES:
            results = [
                await run_trial(Path(temp) / f"{case}-{i}.db", case, bool(i), persona, times[i], connections)
                for i in range(2)
            ]
            a, b = results
            row = {
                "case": case,
                "equal_requests": sum(x == y for x, y in zip(a[0], b[0], strict=False)),
                "requests": len(a[0]),
                "all_equal": a == b,
                "reminders": a[2],
                "trace": a[1],
            }
            assert a[1] == b[1] and a[2] == b[2] == int(case == "reminder")
            print(packed(row), flush=True)
            rows.append(row)
            if case == "life":
                new_scene = "在温室里收拾花盆"
                variant = await run_trial(
                    Path(temp) / "changed-life.db", case, False, persona, [], [], new_scene
                )
                control = {
                    "first_request_equal": a[0][0] == variant[0][0],
                    "second_request_differs_only_by_scene": a[0][1].replace("在琴房收琴谱", new_scene)
                    == variant[0][1]
                    and new_scene in variant[0][1]
                    and new_scene not in a[0][1],
                }
                assert all(control.values())
    report = {
        "cases": rows,
        "changed_scene_control": control,
        "warm_current_life_ms": {
            k: {
                "n": len(t),
                "median": round(statistics.median(t), 3),
                "p95": round(sorted(t)[int(0.95 * len(t)) - 1], 3),
            }
            for k, t in zip(("local", "stdio"), times, strict=False)
        },
        "cold_start_and_list_ms_median": round(statistics.median(connections), 1),
    }
    if output:
        output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(packed({k: v for k, v in report.items() if k != "cases"}))
    return all(r["all_equal"] for r in rows)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", type=Path)
    ap.add_argument("--serve", nargs=2)
    a = ap.parse_args()
    if a.serve:
        asyncio.run(serve(a.serve[0], Path(a.serve[1])))
    else:
        raise SystemExit(0 if asyncio.run(main(a.json)) else 1)
