"""共享测试夹具。"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from app.memory.db import Database
from app.memory.profile import ProfileStore
from app.memory.state import StateStore
from app.memory.store import MemoryStore


@pytest.fixture
def db(tmp_path: Path) -> Iterator[Database]:
    database = Database(tmp_path / "test.db")
    try:
        yield database
    finally:
        database.close()


@pytest.fixture
def store(db: Database) -> MemoryStore:
    return MemoryStore(db)


@pytest.fixture
def profile(db: Database) -> ProfileStore:
    return ProfileStore(db)


@pytest.fixture
def state(db: Database) -> StateStore:
    return StateStore(db)
