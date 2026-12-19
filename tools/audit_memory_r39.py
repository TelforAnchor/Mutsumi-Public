import argparse
import json
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.memory.db import Database
from app.memory.hygiene import apply_hygiene_batch, preview_hygiene, rollback_hygiene_batch


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--world", required=True)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--apply-tier-a", action="store_true")
    mode.add_argument("--rollback")
    args = parser.parse_args()
    if not args.db.is_file():
        parser.error("Database file does not exist")
    if args.rollback or args.apply_tier_a:
        db = Database(args.db)
    else:
        # Migrate and preview only an isolated copy, even for pre-R39 input.
        with closing(sqlite3.connect(args.db.resolve().as_uri() + "?mode=ro", uri=True)) as source:
            db = Database(Path(":memory:"))
            source.backup(db._conn)
            from app.memory.migrate import ensure_r39_schema

            ensure_r39_schema(db)
    with closing(db):
        if args.rollback:
            result = rollback_hygiene_batch(db, args.world, args.rollback)
        else:
            result = preview_hygiene(db, args.world, None)
            if args.apply_tier_a:
                result["execution"] = apply_hygiene_batch(
                    db, args.world, result["batch_id"], expected_hash=result["input_hash"]
                )
        print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
