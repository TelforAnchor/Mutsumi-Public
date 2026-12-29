"""Preview or apply a release delta to the local Web audit. Never contacts a server."""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from fastapi import Response  # noqa: E402

from app.admin.audit_api import Change, _merge, _snapshot  # noqa: E402


def prepare(state, delta):
    """Append requirements and cases. Update only the explicitly reviewed results."""
    if not state.get("catalog"):
        raise ValueError("请先在需求自查页导入完整清单")
    release = delta["release"]
    if not re.fullmatch(r"R\d+(?:\.\d+)*", release):
        raise ValueError("版本号格式应为 R数字 或 R数字.数字")
    if set(delta) - {"release", "requirements", "scenarios", "results"}:
        raise ValueError("未知增量字段")
    catalog = dict(state["catalog"])
    for field in ("requirements", "scenarios"):
        catalog[field] = catalog[field] + delta.get(field, [])
    results = delta["results"]
    if not results or any(not row["target"].startswith(release + " · ") for row in results):
        raise ValueError("每条结果须标出本次版本和环境")
    ids = {row["id"] for row in results}
    if any(row["id"] not in ids for row in delta.get("requirements", [])):
        raise ValueError("新增项也需标明验收状态，规划项填未核对")
    change = Change(revision=state["revision"], catalog=catalog, results=results)
    _merge(state, change)
    return change


def sync(data_dir, delta, expected=None):
    context = SimpleNamespace(settings=SimpleNamespace(data_dir=data_dir))
    before = _snapshot(context, Response())
    change = prepare(before, delta)
    print("revision", change.revision, "batch", delta["release"], "items", [r.id for r in change.results])
    if expected is None:
        print("preview only")
        return
    if expected != change.revision:
        raise ValueError("自查记录已变化，请重新预览")
    # Preserve the complete preceding export in the ignored data directory, separate from chat memory.
    archive = data_dir / "audit-history"
    archive.mkdir(exist_ok=True)
    backup = archive / f"before-v{expected + 1}.json"
    snapshot = json.dumps({"catalog": before["catalog"], "results": before["results"]}, ensure_ascii=False)
    if backup.exists():
        if backup.read_text("utf8") != snapshot:
            raise ValueError("已有不同的同版本备份，请先核对")
    else:
        with backup.open("x", encoding="utf8") as handle:
            handle.write(snapshot)
    result = _snapshot(context, Response(), change)
    if _snapshot(context, Response()) != result:
        raise RuntimeError("写入后出现其他更新，请复核")
    print("saved", result["revision"], "total", len(result["catalog"]["requirements"]))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("delta", type=Path, help="Private JSON with release, results, optional requirements and scenarios")
    parser.add_argument("--apply-revision", type=int, help="Revision from preview. Omit to preview only.")
    args = parser.parse_args()
    sync(ROOT / "data", json.loads(args.delta.read_text("utf-8-sig")), args.apply_revision)
