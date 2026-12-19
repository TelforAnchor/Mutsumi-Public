"""生成运行监测报告。

用法（在仓库根目录）：

    .\\.venv\\Scripts\\python.exe scripts\\monitor_report.py
    .\\.venv\\Scripts\\python.exe scripts\\monitor_report.py --json

报告写到 data/reports/monitor-YYYYMMDD.md；累计有效运行不足 24 小时会提示还差多少。
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.config import get_settings  # noqa: E402
from app.memory.db import Database  # noqa: E402
from app.monitor import build_report, summary  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="生成运行监测报告")
    parser.add_argument("--json", action="store_true", help="只打印摘要 JSON")
    parser.add_argument("--out", default="", help="输出路径（默认 data/reports/monitor-YYYYMMDD.md）")
    args = parser.parse_args()

    settings = get_settings()
    db = Database(settings.db_path)
    try:
        data = summary(db)
        if args.json:
            print(json.dumps(data, ensure_ascii=False, indent=2))
            return 0
        report = build_report(db)
        target = Path(args.out) if args.out else (
            settings.data_dir / "reports" / f"monitor-{datetime.now().date().isoformat()}.md"
        )
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(report, encoding="utf-8")
        print(f"已写入 {target}")
        print(
            f"有效运行 {data['activeHours']:.1f} / {data['targetHours']} 小时"
            + (f"，还差 {data['remainingHours']:.1f} 小时" if data["remainingHours"] else "，已达到门槛")
        )
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
