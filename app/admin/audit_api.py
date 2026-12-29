"""Administrator-only acceptance records, independent of chat history and runtime health."""
from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from typing import Annotated

from fastapi import APIRouter, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field

from app.admin.api import Ctx

router = APIRouter(prefix="/api/system/audit", tags=["audit"])
STATES = ("未核对", "仅见静态证据", "隔离验证通过", "目标环境通过",
          "部分实现", "未实现", "运行失败", "证据不足", "不适用")
Code = Annotated[str, Field(pattern=r"^[A-Z][A-Z0-9_-]{0,31}$")]


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_max_length=32000)


class Requirement(Record):
    id: Code
    group: Code
    title: str
    category: str
    first: bool = False
    source: str = ""
    question: str = ""
    quote: str = ""
    goal: str
    test: str
    verify: str


class Module(Record):
    name: str
    entry: str
    paths: list[str] = Field(default_factory=list)


class Scenario(Record):
    id: Code
    title: str
    ids: list[Code]
    steps: str
    verify: str


class Catalog(Record):
    baseline: str
    instructions: str
    modules: dict[Code, Module]
    requirements: list[Requirement] = Field(min_length=1, max_length=3000)
    scenarios: list[Scenario] = Field(default_factory=list)


class Result(Record):
    id: Code
    status: str
    target: str
    evidence: str
    gap: str
    next: str


class Change(Record):
    revision: int = Field(ge=0)
    catalog: Catalog | None = None
    results: list[Result] = Field(default_factory=list, max_length=3000)
    undo: bool = False


def _merge(old: dict, change: Change) -> dict:
    catalog = change.catalog.model_dump() if change.catalog else old.get("catalog")
    if not catalog:
        raise HTTPException(422, "请先导入核对清单")
    requirements = catalog["requirements"]
    ids = {r["id"] for r in requirements}
    if len(ids) != len(requirements) or any(
        not r["title"].strip() or r["group"] not in catalog["modules"] for r in requirements
    ):
        raise HTTPException(422, "清单编号重复、标题为空或模块不存在")
    cases = catalog["scenarios"]
    if len({c["id"] for c in cases}) != len(cases) or any(
        not c["ids"] or not set(c["ids"]) <= ids for c in cases
    ):
        raise HTTPException(422, "跨模块场景编号重复、为空或引用未知需求")
    if change.catalog and old.get("catalog"):
        titles = {r["id"]: r["title"] for r in requirements}
        if any(titles.get(r["id"]) != r["title"] for r in old["catalog"]["requirements"]):
            raise HTTPException(409, "清单删除或重用了已有编号，请保留原编号和标题")
    results = {r["id"]: r for r in old.get("results", [])}
    seen = set()
    for row in change.results:
        if row.id not in ids or row.id in seen or row.status not in STATES:
            raise HTTPException(422, f"{row.id} 编号未知、重复或状态无效")
        seen.add(row.id)
        if row.status != STATES[0]:
            if not row.target.strip() or not (row.evidence.strip() or row.gap.strip()):
                raise HTTPException(422, f"{row.id} 请填写环境及证据或缺口")
            if row.status in STATES[1:7] and not row.evidence.strip():
                raise HTTPException(422, f"{row.id} 缺少验收证据")
        elif not any(x.strip() for x in (row.target, row.evidence, row.gap, row.next)):
            continue  # Blank template rows must not erase prior results.
        results[row.id] = row.model_dump()
    if not change.catalog and not seen:
        raise HTTPException(422, "没有待保存的条目")
    return {"catalog": catalog, "results": list(results.values())}


def _snapshot(context, response: Response, change: Change | None = None):
    response.headers["Cache-Control"] = "private, no-store"
    path = context.settings.data_dir / "requirement-audit.sqlite3"
    rev, updated, current, previous = 0, "", "{}", None
    if change or path.exists():
        with closing(sqlite3.connect(path)) as db, db:
            if change:
                db.execute("BEGIN IMMEDIATE")
            db.execute("""CREATE TABLE IF NOT EXISTS audit (
                id INTEGER PRIMARY KEY CHECK(id=1), revision INTEGER, updated TEXT,
                current TEXT, previous TEXT)""")
            row = db.execute("SELECT revision,updated,current,previous FROM audit WHERE id=1").fetchone()
            if row:
                rev, updated, current, previous = row
            if change:
                if rev != change.revision:
                    raise HTTPException(409, "另一窗口已更新进度，请刷新后再保存")
                if change.undo:
                    if not previous or change.catalog or change.results:
                        raise HTTPException(409, "当前没有可撤销的保存")
                    current, previous = previous, None
                else:
                    data = _merge(json.loads(current), change)
                    previous = current if rev else None
                    current = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
                    if len(current.encode()) > 12_000_000:
                        raise HTTPException(413, "核对记录过大，请缩短证据")
                rev += 1
                updated = datetime.now(timezone.utc).isoformat(timespec="seconds")
                db.execute("INSERT OR REPLACE INTO audit VALUES(1,?,?,?,?)",
                           (rev, updated, current, previous))
    return dict(revision=rev, updated=updated, canUndo=bool(previous), states=STATES,
                **json.loads(current))


@router.get("")
def read_audit(context: Ctx, response: Response):
    return _snapshot(context, response)


@router.put("")
def write_audit(context: Ctx, response: Response, change: Change):
    return _snapshot(context, response, change)
