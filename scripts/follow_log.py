"""Follow the runtime log by name, releasing the file between polls for Windows rotation."""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path


def lines(path: Path, interval: float = 0.15):
    identity = None
    offset = 0
    pending = b""
    while True:
        try:
            with path.open("rb") as stream:
                stat = os.fstat(stream.fileno())
                current = (stat.st_dev, stat.st_ino)
                if identity is None:
                    # Read back just enough blocks for the initial 80 lines.
                    cursor = stat.st_size
                    newlines = 0
                    while cursor and newlines <= 80:
                        size = min(8192, cursor)
                        cursor -= size
                        stream.seek(cursor)
                        newlines += stream.read(size).count(b"\n")
                    stream.seek(cursor)
                    initial = stream.read(stat.st_size - cursor)
                    data = b"\n".join(initial.split(b"\n")[-81:])
                else:
                    if current != identity or stat.st_size < offset:
                        offset, pending = 0, b""
                    stream.seek(offset)
                    data = stream.read()
                identity, offset = current, stream.tell()
            complete = (pending + data).split(b"\n")
            pending = complete.pop()
            for line in complete:
                yield line.rstrip(b"\r").decode("utf-8", errors="replace")
        except (FileNotFoundError, PermissionError):
            pass
        time.sleep(interval)


if __name__ == "__main__":
    for line in lines(Path(sys.argv[1])):
        print(line, flush=True)
