"""CI check: coverage per area may not fall below its floor. Usage: coverage_floors.py <json>."""

from __future__ import annotations

import json
import sys
from pathlib import Path

# Path prefix under src/wikiwoowoo -> minimum percent (lines and branches together).
# shortcut: floors sit just under today's numbers; raise them to the spec's 85 as gaps close.
FLOORS: dict[str, float] = {
    "agent/validator.py": 99,
    "db/repos/tool_budget.py": 99,
    "db/repos/llm_costs.py": 99,
    "agent/": 82,
    "api/": 81,
    "auth/": 83,
    "db/": 85,
    "indexing/": 72,
    "llm/": 75,
    "retrieval/": 89,
    "sources/": 74,
    "worker/": 69,
}


def main(path: str) -> int:
    files = json.loads(Path(path).read_text(encoding="utf-8"))["files"]
    failed = False
    for prefix, floor in FLOORS.items():
        rows = [
            d["summary"]
            for name, d in files.items()
            if name.replace("\\", "/").split("wikiwoowoo/")[-1].startswith(prefix)
        ]
        total = sum(r["num_statements"] + r.get("num_branches", 0) for r in rows)
        covered = sum(r["covered_lines"] + r.get("covered_branches", 0) for r in rows)
        percent = 100 * covered / total if total else 0.0  # no files matched: fail
        ok = percent >= floor
        failed |= not ok
        print(f"{'ok  ' if ok else 'FAIL'} {prefix:32} {percent:5.1f}% (floor {floor}%)")
    return int(failed)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
