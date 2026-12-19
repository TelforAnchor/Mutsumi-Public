"""Deterministic local R40 release gates, no provider or application startup."""

import asyncio
import sqlite3
import sys
from contextlib import closing
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.memory import compiler as c
from app.memory.db import Database
from clients.sync.replica import project_mobile_snapshot

T = int(datetime.fromisoformat("2026-12-15T12:00:00+08:00").timestamp())
W = "r40"


async def evaluate(db):
    checks = []

    def gate(name, ok):
        if not ok:
            raise AssertionError(name)
        checks.append(name)
        print("PASS", name)

    def add(text, at, role="user"):
        return db.execute(
            """INSERT INTO messages(world_id,conversation_id,role,content,epoch,iso)
            VALUES(?,'local',?,?,?,?)""",
            (W, role, text, at, datetime.fromtimestamp(at, c.LOCAL).isoformat()),
        ).lastrowid

    def review(at=T):
        return c.review(db, W, at)

    first = add("考试有点烦", T - c.DAY)
    add("论文好烦", T - 3600, "assistant")
    add("如果我和你同居，我会很烦。工作很烦吗？我没有心事。心理防御", T - 1800)
    await c.compile_card(db, W, now=T, scheduled=True)
    info = review()
    gate("user-only roots", info["current"]["root_source_ids"] == [first])
    gate("clause scope", len(info["current"]["rejected"]) == 4)
    gate(
        "diagnosis audit",
        "诊断词" in str(info["current"]["rejected"]) and "心理防御" not in str(info["current"]["card"]),
    )
    gate("72h", info["concerns"][0]["expires_at"] == T + 2 * c.DAY)
    gate("partition", not c.director_view(db, "other", T))
    gate("idle dedup", (await c.compile_card(db, W, now=T, scheduled=True))["status"] == "idle")
    add("考试还是很烦", T)
    gate("silence", (await c.compile_card(db, W, now=T + 1799, scheduled=True))["status"] == "idle")
    await c.compile_card(db, W, now=T + 1800, scheduled=True)
    row = review(T + 1800)["concerns"][0]
    gate("repeat 7d", row["repeated"] and row["expires_at"] == T + 7 * c.DAY)
    actor = c.render_actor_card(db, W, T + 1800)
    gate(
        "minimal actor",
        0 < len(actor) <= 200
        and "12月14日" in actor
        and "12月15日" in actor
        and "考试还是很烦" in actor
        and len(actor.splitlines()) <= 3,
    )
    c.freeze(db, W, True, T + 1801)
    gate(
        "freeze",
        not c.contact_material(db, W, T + 1801)
        and (await c.compile_card(db, W, now=T + 1801))["status"] == "frozen",
    )
    c.freeze(db, W, False, T + 1802)
    gate(
        "single mention",
        c.mark_concern_mentioned(db, W, row["id"], T + 1802)
        and not c.mark_concern_mentioned(db, W, row["id"], T + 1803),
    )
    add("考试怎么样了", T + 1804, "assistant")
    await c.compile_card(db, W, now=T + 1804, mode="nightly")
    after = review(T + 1804)["concerns"][0]
    gate("no self reinforcement", all(row[k] == after[k] for k in ("expires_at", "salience", "evidence_ids")))
    c.settle_user_turn(db, W, "别提了", T + 1805)
    gate("refusal", review(T + 1805)["concerns"][0]["status"] == "rejected")
    gate(
        "rollback",
        c.rollback(db, W, 1, T + 1806)["version"] == 4 and not c.render_actor_card(db, W, T + 1806),
    )
    add("论文很烦", T + 1807)
    await c.compile_card(db, W, now=T + 1807)
    gate(
        "silent expiry",
        any(
            i["status"] == "expired" and not i["mention_count"]
            for i in review(T + 1807 + 3 * c.DAY)["concerns"]
        ),
    )
    gate("counselor", not c.clean("不回也没关系") and not c.clean("连续失眠"))
    with closing(sqlite3.connect(":memory:")) as snapshot:
        db._conn.backup(snapshot)
        project_mobile_snapshot(snapshot)
        gate(
            "v22 projection",
            not snapshot.execute(
                "SELECT 1 FROM sqlite_master WHERE name IN ('working_memory_cards','latent_concerns')"
            ).fetchone(),
        )
    gate("lossless", db.scalar("SELECT count(*) FROM messages") == 6)
    print(f"{len(checks)}/{len(checks)} PASS")


if __name__ == "__main__":
    with TemporaryDirectory() as root, closing(Database(Path(root) / "gates.db")) as db:
        asyncio.run(evaluate(db))
