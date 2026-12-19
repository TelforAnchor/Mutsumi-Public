"""Create and verify a private memory backup without opening the live database for writes."""
import argparse
import gzip
import hashlib
import json
import shutil
import sqlite3
import struct
from datetime import datetime
from pathlib import Path


def table_hashes(db):
    result = {}
    for (table,) in db.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"):
        ident = '"' + table.replace('"', '""') + '"'
        digest = hashlib.sha256()
        count = 0
        for row in db.execute("SELECT * FROM " + ident):
            count += 1
            for value in row:
                if value is None:
                    tag, raw = b'n', b''
                elif isinstance(value, bytes):
                    tag, raw = b'b', value
                elif isinstance(value, float):
                    tag, raw = b'f', struct.pack('>d', value)
                else:
                    tag, raw = (b'i' if isinstance(value, int) else b's'), str(value).encode()
                digest.update(tag + struct.pack('>Q', len(raw)) + raw)
        result[table] = [count, digest.hexdigest()]
    return result


def preserve(data, peer):
    data = data.resolve()
    target = data / "backups" / ("owner-preservation-" + datetime.now().strftime("%Y%m%d-%H%M%S-%f"))
    target.mkdir(parents=True, exist_ok=False)
    hashes = {}
    with sqlite3.connect((data / "mutsumi.db").as_uri() + "?mode=ro", uri=True) as source:
        source.execute("BEGIN")
        row = source.execute("SELECT world_id FROM contacts WHERE peer_id=? AND kind='private'", (peer,)).fetchone()
        if not row:
            raise ValueError("No historical owner binding")
        with sqlite3.connect(target / "mutsumi.db") as dest:
            source.backup(dest)
            tables = table_hashes(source)
            if tables != table_hashes(dest) or dest.execute("PRAGMA integrity_check").fetchone() != ("ok",):
                raise RuntimeError("SQLite backup verification failed")
        for folder in ("archives", "media", "video"):
            for file in sorted((data / folder).rglob("*")):
                if not file.is_file():
                    continue
                rel = file.relative_to(data)
                copied = target / rel
                copied.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(file, copied)
                digest = hashlib.sha256(copied.read_bytes()).hexdigest()
                if digest != hashlib.sha256(file.read_bytes()).hexdigest():
                    raise RuntimeError("Changed sidecar: " + str(rel))
                hashes[rel.as_posix()] = digest
        refs = source.execute("SELECT raw_archive_ref,'' FROM episodes WHERE raw_archive_ref!='' UNION "
                              "SELECT archive_ref,archive_hash FROM consolidation_batches WHERE archive_ref!=''")
        for ref, expected in refs:
            path = (target / ref).resolve()
            if not path.is_relative_to(target / "archives") or not path.is_file():
                raise RuntimeError("Missing or invalid archive reference")
            with gzip.open(path) as stream:
                for line in stream:
                    json.loads(line)
            if expected and hashes.get(path.relative_to(target).as_posix()) != expected:
                raise RuntimeError("Archive does not match recorded digest")
    pin = data / "owner-binding.json"
    if pin.is_file():
        pin_data = pin.read_bytes()
        if json.loads(pin_data) != {"peer_id": peer, "world_id": row[0]}:
            raise RuntimeError("Owner binding mismatch")
        (target / pin.name).write_bytes(pin_data)
        hashes[pin.name] = hashlib.sha256(pin_data).hexdigest()
    manifest = {"owner": peer, "world_id": row[0], "tables": tables, "files": hashes}
    (target / "verified.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    print(f"Verified {len(tables)} tables and {len(hashes)} files: {target}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("data", type=Path)
    parser.add_argument("peer", type=int)
    args = parser.parse_args()
    preserve(args.data, args.peer)
