"""TDCC-owned validation of a current-week data-only source transaction."""
from __future__ import annotations
import argparse
import csv
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

def require(condition, message):
    if not condition:
        raise ValueError(message)

def csv_rows(root, path):
    with (root / path).open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def validate(root: Path) -> str:
    readiness = json.loads((root / "output/latest/tdcc_weekly_data_readiness_latest.json").read_text(encoding="utf-8"))
    from scripts.tdcc_weekly_data_readiness import build_readiness_report, taipei_today
    require(readiness.get("as_of_date") == taipei_today(), "TDCC readiness is not from this assessment date")
    expected = build_readiness_report(as_of_date=readiness["as_of_date"],
                                     official_dates=readiness["official_dates"])
    for key in ("status", "target_week_start", "target_week_end", "selected_official_date"):
        require(readiness.get(key) == expected[key], f"TDCC official week mismatch: {key}")
    require(expected["status"] == "pass", "TDCC expected official week is not available")
    target = expected["selected_official_date"]
    for path in (f"output/history/tdcc/tdcc_latest_ratio_raw_{target}.csv",
                 f"output/history/tdcc/tdcc_holder_ratio_{target}.csv",
                 "output/latest/tdcc_holder_ratio_latest.csv"):
        rows = csv_rows(root, path)
        require(len(rows) >= 1000, f"TDCC incomplete source: {path}")
        require({r["date"] for r in rows} == {target}, f"TDCC source date mismatch: {path}")
        keys = [(r.get("code"), r.get("level", "")) for r in rows]
        require(len(keys) == len(set(keys)), f"TDCC duplicate source identity: {path}")
    require((root / f"output/history/tdcc/tdcc_holder_ratio_{target}.csv").read_bytes()
            == (root / "output/latest/tdcc_holder_ratio_latest.csv").read_bytes(),
            "TDCC latest data snapshot differs from its dated source")
    return target


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo-root", type=Path, default=Path("."))
    args = parser.parse_args()
    print(json.dumps({"target": validate(args.repo_root), "status": "validated"}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
