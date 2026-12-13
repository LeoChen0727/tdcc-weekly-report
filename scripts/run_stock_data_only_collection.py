"""Collect existing objective source families without running model/report producers.

Each invocation owns one source transaction. Only a validated transaction may be
published; failures stay in the disposable Actions checkout and evidence artifact.
"""
from __future__ import annotations

import argparse
from collections import Counter
import csv
import hashlib
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from datetime import datetime
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
COMPONENTS = ("price", "price_history", "revenue", "tdcc", "warrant", "abnormal", "index", "futures")
DAILY_COMPONENTS = tuple(x for x in COMPONENTS if x not in {"tdcc", "price_history"})
PRODUCERS = {
    "price": ("fetch_official_daily_price.py", "scripts/build_stock_price_history.py"),
    "price_history": ("scripts/build_stock_price_history.py", "scripts/validate_daily_price_history_continuity.py"),
    "revenue": ("scripts/build_monthly_revenue_history.py",),
    "tdcc": ("scripts/tdcc_weekly_data_readiness.py", "tdcc_holder_ratio_top10.py"),
    "warrant": ("scripts/fetch_official_warrant_daily.py",),
    "abnormal": ("scripts/fetch_market_abnormal_status.py",),
    "index": ("scripts/update_market_index_history.py",),
    "futures": ("scripts/fetch_futures_options_indicators.py",),
}


def command(root: Path, args: list[str], *, env=None, payload=None) -> str:
    result = subprocess.run(args, cwd=root, env=env, input=payload,
                            capture_output=True, text=True, encoding="utf-8")
    if result.stdout:
        print(result.stdout, end="", flush=True)
    if result.returncode:
        raise RuntimeError(f"command failed ({result.returncode}): {args}: {result.stderr}")
    return result.stdout.rstrip("\r\n")


def git(root: Path, *args: str, env=None, payload=None) -> str:
    # Git object/index operations only; never transition an existing worktree.
    result = subprocess.run(["git", *args], cwd=root, env=env, input=payload,
                            capture_output=True, text=True, encoding="utf-8")
    if result.returncode:
        raise RuntimeError(f"git {args[0]} failed: {result.stderr}")
    return result.stdout.rstrip("\r\n")


def read_json(root: Path, path: str):
    return json.loads((root / path).read_text(encoding="utf-8-sig"))


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def csv_rows(root: Path, path: str) -> list[dict[str, str]]:
    with (root / path).open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def changed_paths(root: Path) -> list[str]:
    raw = git(root, "status", "--porcelain=v1", "-z", "--untracked-files=all")
    paths = []
    for item in raw.split("\0"):
        if not item:
            continue
        require(item[:2] in {" M", "M ", "A ", "??"}, f"unsafe change status: {item}")
        paths.append(item[3:])
    return sorted(set(paths))


def allowed_path(component: str, path: str, target: str) -> bool:
    patterns = {
        "price": [rf"data/daily_price/(?:daily_price_)?{target}\.csv",
                  r"output/latest/official_daily_price_latest\.csv",
                  r"output/latest/official_price_fetch_latest\.(?:json|md)",
                  r"output/debug/official_price_fetch_debug_latest\.md"],
        "price_history": [r"data/stock_price_history/[0-9A-Za-z]+\.csv",
                          r"(?:output|docs)/latest/stock_price_history_manifest\.(?:csv|json|md)"],
        "revenue": [r"data/monthly_revenue_history/monthly_revenue_history\.csv",
                    r"data/monthly_revenue_history/raw/[^/]+\.csv",
                    r"output/latest/research_backtest/monthly_revenue_history(?:_source_status)?_latest\.(?:csv|json|md)",
                    r"docs/latest/monthly_revenue_history_latest\.(?:csv|md)"],
        "tdcc": [rf"output/history/tdcc/(?:tdcc_latest_ratio_raw_|tdcc_holder_ratio_|tdcc_invalid_holder_distribution_){target}\.csv",
                 r"output/latest/tdcc_(?:holder_ratio|invalid_holder_distribution)_latest\.csv",
                 r"output/latest/tdcc_weekly_data_readiness_latest\.(?:json|md)"],
        "warrant": [rf"output/history/warrant_daily/warrant_daily_{target}\.csv",
                    rf"data/warrant_daily/{target}\.csv",
                    r"output/latest/warrant_(?:daily_raw_latest\.csv|daily_fetch_latest\.md|source_status_latest\.(?:json|md))",
                    r"output/debug/warrant_fetch_debug_latest\.(?:csv|md)"],
        "abnormal": [rf"data/market_abnormal_status/bundles/{target}/.+",
                     r"output/history/market_abnormal_status/market_abnormal_status_history\.csv",
                     r"(?:output|docs)/latest/market_abnormal_status_latest\.(?:csv|md)"],
        "index": [r"data/market_index(?:_ohlc)?_history\.csv",
                  r"output/latest/market_(?:index_source_status_latest\.(?:json|md)|benchmark_latest\.csv)"],
        "futures": [r"data/futures_options/[^/]+_history\.csv",
                    rf"data/futures_options/raw/[^/]+_{target}\.csv",
                    r"output/latest/futures_options_[^/]+_latest\.(?:csv|json|md)",
                    r"output/latest/taiwan_vix_latest\.csv"],
    }
    return any(re.fullmatch(pattern, path) for pattern in patterns[component])


def validate_accumulation(root: Path, paths: list[str], target: str) -> None:
    """Retain all older source/history rows; this is not a historical repair."""
    for path in paths:
        if not path.endswith(".csv") or not (path.startswith("data/") or "_history.csv" in path):
            continue
        result = subprocess.run(["git", "show", f"HEAD:{path}"], cwd=root,
                                capture_output=True, text=True, encoding="utf-8")
        if result.returncode:
            continue  # A new dated snapshot has no preimage.
        before = list(csv.DictReader(io.StringIO(result.stdout.lstrip("\ufeff"))))
        after = csv_rows(root, path)
        if not before:
            continue
        date_key = next((key for key in ("revenue_period", "target_date", "date", "日期") if key in before[0]), None)
        if not date_key:
            continue
        prior = [row for row in before if re.sub(r"\D", "", row[date_key]) != target]
        observed = Counter(tuple(sorted(row.items())) for row in after)
        missing = Counter(tuple(sorted(row.items())) for row in prior) - observed
        require(not missing, f"collection would rewrite/drop older source rows: {path}")
        previous = Counter(tuple(sorted(row.items())) for row in before)
        additions = observed - previous
        require(all(re.sub(r"\D", "", dict(row)[date_key]) == target for row in additions),
                f"collection would backfill dates outside its current source target: {path}")


def annual_calendar_projection(payload: bytes, year: int) -> bytes:
    data = json.loads(payload.decode("utf-8-sig"))
    require(data.get("stat") == "ok" and data.get("date") == f"{year}0101",
            "TWSE year-specific calendar identity mismatch")
    require(bool(re.search(rf"\b{year - 1911}\s*年", data.get("title", "")))
            and data.get("fields") == ["日期", "名稱", "說明"], "TWSE calendar title/schema mismatch")
    rows = data.get("data")
    require(isinstance(rows, list) and bool(rows), "TWSE annual calendar has no rows")
    dates = set()
    normalized = []
    for row in rows:
        require(isinstance(row, list) and len(row) == 3, "TWSE calendar malformed row")
        date = datetime.strptime(row[0], "%Y-%m-%d")
        require(date.year == year and row[0] not in dates, "TWSE calendar wrong year/duplicate date")
        require(isinstance(row[1], str) and bool(row[1].strip()) and isinstance(row[2], str),
                "TWSE calendar malformed name/description")
        dates.add(row[0])
        normalized.append({"Date": f"{year - 1911:03d}{date:%m%d}",
                           "Name": row[1], "Description": row[2]})
    return json.dumps(normalized, ensure_ascii=False).encode("utf-8")


def market_target(root: Path, evidence: dict | None = None) -> str:
    # Keep the existing calendar/emergency/confirmation trust boundary. Do not
    # derive a trading date from stale report metadata, weekdays or a local file.
    sys.path.insert(0, str(root))
    from scripts import market_session_calendar as calendar
    year = datetime.now(ZoneInfo("Asia/Taipei")).year
    endpoint = f"https://www.twse.com.tw/holidaySchedule/holidaySchedule?response=json&date={year}0101"

    def fetch(url, timeout):
        if url == calendar.TWSE_ANNUAL_CALENDAR_URL:
            raw = calendar.fetch_url_bytes(endpoint, timeout)
            if evidence is not None:
                evidence.update(annual_calendar_url=endpoint,
                                annual_calendar_raw_sha256=hashlib.sha256(raw).hexdigest())
            return annual_calendar_projection(raw, year)
        return calendar.fetch_url_bytes(url, timeout)

    state = calendar.refresh_market_session_status(root, phase="preflight", write_files=False,
                                                   fetch_bytes=fetch)
    if evidence is not None:
        evidence["market_session"] = state
    print(json.dumps({"data_only_calendar_url": endpoint, "market_session": state}, ensure_ascii=False))
    if state["market_status"] in {"closed_scheduled", "closed_emergency"}:
        return ""
    require(state.get("should_run_daily_pipeline") is True,
            f"official market session blocked: {state.get('reason_code')}: {state.get('reason')}")
    require(state.get("reason_code") == "awaiting_official_price_confirmation"
            or state.get("market_status") == "open_confirmed", "invalid market preflight")
    target = str(state.get("expected_main_price_date", ""))
    require(bool(re.fullmatch(r"20\d{6}", target)), "official target date is missing")
    require(target.startswith(str(year)), "cross-year target requires its own official calendar")
    return target


def validate_tdcc(root: Path, readiness: dict) -> str:
    from scripts.tdcc_weekly_data_readiness import build_readiness_report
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


def collect(root: Path, component: str) -> dict:
    sys.path.insert(0, str(root))
    run = lambda *args, env=None: command(root, [sys.executable, "-B", *args], env=env)
    target = ""
    source_evidence = {}
    if component == "tdcc":
        run("scripts/tdcc_weekly_data_readiness.py")
        readiness = read_json(root, "output/latest/tdcc_weekly_data_readiness_latest.json")
        run("tdcc_holder_ratio_top10.py", "--fetch-only", "--use-existing-readiness")
        target = validate_tdcc(root, readiness)
    elif component == "revenue":
        run("scripts/build_monthly_revenue_history.py")
        run("scripts/validate_monthly_revenue_history.py")
        statuses = read_json(root, "output/latest/research_backtest/monthly_revenue_history_source_status_latest.json")
        require({r.get("market") for r in statuses} == {"listed", "otc"}
                and all(r.get("status") == "ok" for r in statuses),
                "monthly revenue requires both live official sources; cached history is not a new collection")
        rows = csv_rows(root, "data/monthly_revenue_history/monthly_revenue_history.csv")
        target = max(r["revenue_period"] for r in rows)
    else:
        target = market_target(root, source_evidence)
        if not target:
            return {"component": component, "status": "closed_no_collection", "target": "",
                    "official_source_evidence": source_evidence}
        if component in {"price", "price_history"}:
            if component == "price":
                run("fetch_official_daily_price.py", env={**os.environ, "OFFICIAL_PRICE_TARGET_DATE": target})
            proof = read_json(root, "output/latest/official_price_fetch_latest.json")
            require(proof.get("is_target_date") is True and proof.get("full_market_ok") is True
                    and proof.get("saved_price_date") == target, "price is not exact-date full-market data")
            from scripts.market_session_calendar import read_official_price_confirmation
            confirmed, _confirmation, reason = read_official_price_confirmation(root, target)
            require(confirmed, f"official price payload confirmation failed: {reason}")
            if component == "price_history":
                run("scripts/build_stock_price_history.py", "--incremental-latest")
                run("scripts/validate_daily_price_history_continuity.py", "--main-price-date", target,
                    "--no-write-report")
        elif component == "warrant":
            run("scripts/fetch_official_warrant_daily.py", "--date", target, "--require-current-usable")
            from scripts.validate_warrant_source_status import validate_status
            errors = validate_status(read_json(root, "output/latest/warrant_source_status_latest.json"),
                                     allow_noncritical_grace=False, require_formal_current=True,
                                     expected_date=target)
            require(not errors, f"warrant source validation failed: {errors}")
            # Retain the existing database mirror without invoking its former
            # report producer (which also builds rankings/performance/PDF).
            source = root / f"output/history/warrant_daily/warrant_daily_{target}.csv"
            target_path = root / f"data/warrant_daily/{target}.csv"
            target_path.parent.mkdir(parents=True, exist_ok=True)
            target_path.write_bytes(source.read_bytes())
        elif component == "abnormal":
            run("scripts/fetch_market_abnormal_status.py", "--target-date", target)
        elif component == "index":
            run("scripts/update_market_index_history.py", "--target-date", target, "--months", "1")
            proof = read_json(root, "output/latest/market_index_source_status_latest.json")
            require(proof.get("observed_dates") == {"TWSE": target, "TPEX": target}
                    and proof.get("fallback_used") is False and proof.get("future_rows_used") is False,
                    "market index is not exact-date official data")
        elif component == "futures":
            run("scripts/fetch_futures_options_indicators.py", "--start-date", target,
                "--end-date", target, "--require-exact-source-dates")
            proof = read_json(root, "output/latest/futures_options_source_status_latest.json")
            require(proof.get("overall_status") == "ready"
                    and all(v.get("status") == "ok" for v in proof.get("sources", {}).values()),
                    "futures/options require all current official sources without fallback")
    paths = changed_paths(root)
    require(all(allowed_path(component, p, target) for p in paths),
            f"collector changed paths outside {component} scope: "
            f"{[p for p in paths if not allowed_path(component, p, target)]}")
    validate_accumulation(root, paths, target)
    return {"component": component, "status": "validated", "target": target, "paths": paths,
            "official_source_evidence": source_evidence,
            "sha256": {p: hashlib.sha256((root / p).read_bytes()).hexdigest() for p in paths}}


def publish(root: Path, report: dict, evidence: Path) -> str:
    paths = report.get("paths", [])
    if not paths:
        return ""
    base = git(root, "rev-parse", "HEAD")
    git(root, "add", "--", *paths)
    require(sorted(git(root, "diff", "--cached", "--name-only").splitlines()) == paths,
            "actual staged write scope differs from validated paths")
    for path in paths:
        require(hashlib.sha256((root / path).read_bytes()).hexdigest() == report["sha256"][path],
                f"validated source changed before publication: {path}")
    entries = git(root, "ls-files", "--stage", "-z", "--", *paths)
    required_code = {".github/workflows/stock_data_only.yml",
                     "scripts/run_stock_data_only_collection.py", "scripts/market_session_calendar.py",
                     "scripts/tracking_utils.py", *PRODUCERS[report["component"]]}
    for attempt in range(3):
        git(root, "fetch", "origin", "main")
        remote = git(root, "rev-parse", "origin/main")
        git(root, "merge-base", "--is-ancestor", base, remote)
        changed = set(git(root, "diff", "--name-only", base, remote).splitlines())
        require(not changed.intersection(set(paths) | required_code),
                "moving main overlaps actual staged data or collection code; recollect from current main")
        # A separate index overlays only verified blobs on moving main. This is
        # a normal forward commit, with no checkout/reset/rebase/force push.
        index = evidence / f"publish-{attempt}.index"
        env = {**os.environ, "GIT_INDEX_FILE": str(index.resolve())}
        git(root, "read-tree", remote, env=env)
        git(root, "update-index", "-z", "--index-info", env=env, payload=entries.rstrip("\0") + "\0")
        tree = git(root, "write-tree", env=env)
        commit = git(root, "commit-tree", tree, "-p", remote, "-m",
                     f"Accumulate {report['component']} official data {report['target']}")
        report["candidate_commit"] = commit
        result = subprocess.run(["git", "push", "origin", f"{commit}:refs/heads/main"], cwd=root,
                                capture_output=True, text=True, encoding="utf-8")
        if result.returncode == 0:
            git(root, "fetch", "origin", "main")
            git(root, "merge-base", "--is-ancestor", commit, "origin/main")
            return commit
        print(result.stderr, flush=True)
    raise RuntimeError("data-only publish did not converge after three ordinary pushes")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--component", choices=COMPONENTS, required=True)
    parser.add_argument("--evidence-dir", type=Path, required=True)
    parser.add_argument("--publish", action="store_true")
    args = parser.parse_args()
    args.evidence_dir.mkdir(parents=True, exist_ok=True)
    report = {"component": args.component, "status": "failed", "source_sha": git(ROOT, "rev-parse", "HEAD")}
    try:
        require(not git(ROOT, "status", "--porcelain"), "collector requires a clean checkout")
        if args.publish:
            require(os.environ.get("GITHUB_REF") == "refs/heads/main"
                    and os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch",
                    "data-only publication requires a main workflow_dispatch")
        report.update(collect(ROOT, args.component))
        if args.publish:
            report["published_commit"] = publish(ROOT, report, args.evidence_dir)
        print(json.dumps({k: v for k, v in report.items() if k not in {"paths", "sha256"}},
                         ensure_ascii=False), flush=True)
        return 0
    except Exception as exc:
        report.update(status="failed", error=str(exc))
        print(f"ERROR: {exc}", file=sys.stderr, flush=True)
        return 1
    finally:
        (args.evidence_dir / "collection.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    raise SystemExit(main())
