from __future__ import annotations

import json
import hashlib
from pathlib import Path
import subprocess

import pytest

from scripts import run_stock_data_only_collection as runner
from scripts import resolve_stock_data_only_market_session as adapter


def calendar_payload(**updates):
    value = {"stat": "ok", "date": "20260101", "title": "115 年市場開休市日期",
             "fields": ["日期", "名稱", "說明"],
             "data": [["2026-01-01", "元旦", "休市"], ["2026-01-02", "開始交易日", "交易"]]}
    value.update(updates)
    return json.dumps(value, ensure_ascii=False).encode()


def test_calendar_adapter_preserves_existing_holiday_semantics():
    from scripts.market_session_calendar import parse_twse_annual_calendar
    closed, years = parse_twse_annual_calendar(adapter.annual_calendar_projection(calendar_payload(), 2026))
    assert closed == {"20260101": "元旦"}
    assert years == {2026}


@pytest.mark.parametrize("updates", [
    {"stat": "error"}, {"date": "20270101"}, {"title": "116 年市場開休市日期"},
    {"fields": ["date", "name", "description"]}, {"data": []},
    {"data": [["2027-01-01", "元旦", "休市"]]},
    {"data": [["2026-01-01", "元旦", "休市"], ["2026-01-01", "重複", ""]]},
    {"data": [["2026-02-30", "錯誤日期", ""]]},
])
def test_calendar_adapter_fails_closed(updates):
    with pytest.raises((ValueError, TypeError)):
        adapter.annual_calendar_projection(calendar_payload(**updates), 2026)


@pytest.mark.parametrize("component", runner.COMPONENTS)
@pytest.mark.parametrize("path", ["README.md", "output/latest/data_freshness_latest.csv",
    "output/latest/daily_candidate_model_signals_latest.csv",
    "output/latest/tdcc_weekly_candidate_highlight_latest.pdf", "scripts/stock_daily_monitor.py",
    "output/history/tdcc/tdcc_weekly_report_20261211.md"])
def test_no_collector_can_publish_models_reports_or_readiness(component, path):
    assert not runner.allowed_path(component, path, "20261211")


def test_price_snapshot_and_derived_history_are_separate_transactions():
    assert runner.allowed_path("price", "data/daily_price/daily_price_20261211.csv", "20261211")
    assert not runner.allowed_path("price", "data/daily_price/daily_price_20261210.csv", "20261211")
    assert not runner.allowed_path("price", "data/stock_price_history/2330.csv", "20261211")
    assert runner.allowed_path("price_history", "data/stock_price_history/2330.csv", "20261211")
    assert not runner.allowed_path("price_history", "output/latest/official_daily_price_latest.csv", "20261211")


@pytest.mark.parametrize("proof", [
    {"target_date": "20261211", "access_mode": "historical_unavailable", "latest_rows": 0},
    {"target_date": "20261210", "access_mode": "live_current_endpoints", "latest_rows": 42},
    {"target_date": "20261211", "latest_rows": 42},
])
def test_abnormal_unavailable_or_wrong_date_never_reaches_publication(tmp_path, monkeypatch, proof):
    monkeypatch.setattr(runner, "market_target", lambda *args: "20261211")
    monkeypatch.setattr(runner, "command", lambda *args, **kwargs: json.dumps(proof))
    monkeypatch.setattr(runner, "changed_paths", lambda *args: pytest.fail("unavailable transaction reached staging"))
    with pytest.raises(ValueError, match="requires exact-target raw sources"):
        runner.collect(tmp_path, "abnormal")


@pytest.mark.parametrize("access_mode", ["live_current_endpoints", "exact_target_bundle_replay"])
@pytest.mark.parametrize("latest_rows", [0, 42])
def test_abnormal_complete_source_allows_true_empty_or_nonempty_result(tmp_path, monkeypatch, access_mode, latest_rows):
    proof = {"target_date": "20261211", "access_mode": access_mode, "latest_rows": latest_rows}
    monkeypatch.setattr(runner, "market_target", lambda *args: "20261211")
    monkeypatch.setattr(runner, "command", lambda *args, **kwargs: json.dumps(proof))
    monkeypatch.setattr(runner, "changed_paths", lambda *args: [])
    result = runner.collect(tmp_path, "abnormal")
    assert result["status"] == "validated"
    assert result["official_source_evidence"]["abnormal_collection"] == proof


def init_repository(root):
    root.mkdir()
    runner.git(root, "init", "-b", "main")
    runner.git(root, "config", "user.name", "fixture")
    runner.git(root, "config", "user.email", "fixture@example.invalid")
    (root / "tracked.txt").write_text("initial")
    runner.git(root, "add", ".")
    runner.git(root, "commit", "-m", "initial")


@pytest.mark.parametrize("failures", [0, 2, 3])
def test_warrant_same_job_retry_is_bounded_and_requires_same_date_usable(failures, monkeypatch):
    calls, sleeps = [], []
    monkeypatch.setattr(runner.time, "sleep", sleeps.append)
    def fetch(*args, env=None):
        calls.append((args, env))
        if len(calls) <= failures:
            raise RuntimeError("no same-date usable quotes")
    if failures == 3:
        with pytest.raises(RuntimeError, match="no same-date usable quotes"):
            runner.fetch_current_warrant(fetch, "20261211")
    else:
        runner.fetch_current_warrant(fetch, "20261211")
    assert len(calls) == min(failures + 1, 3)
    assert sleeps == ([10, 20] if failures else [])
    for args, env in calls:
        assert args == ("scripts/fetch_official_warrant_daily.py", "--date", "20261211", "--require-current-usable")
        assert env["OFFICIAL_WARRANT_REQUEST_TIMEOUT"] == "20"
        assert env["OFFICIAL_WARRANT_FETCH_MAX_SECONDS"] == "180"


def test_failure_diagnostics_never_present_unchanged_old_status_as_current(tmp_path):
    root = tmp_path / "repo"
    init_repository(root)
    path = root / "output/latest/warrant_source_status_latest.json"
    path.parent.mkdir(parents=True)
    path.write_text('{"data_date": "20261112"}', encoding="utf-8")
    runner.git(root, "add", ".")
    runner.git(root, "commit", "-m", "prior status")
    assert runner.failure_diagnostics(root, "warrant") == {}
    path.write_text('{"data_date": "20261211", "quote_rows": 0}', encoding="utf-8")
    assert json.loads(runner.failure_diagnostics(root, "warrant")[path.relative_to(root).as_posix()])["quote_rows"] == 0
    assert runner.failure_diagnostics(root, "price") == {}


def test_first_status_record_preserves_tracked_modification_prefix(tmp_path):
    root = tmp_path / "repo"
    init_repository(root)
    (root / "tracked.txt").write_text("changed")
    assert runner.git(root, "status", "--porcelain=v1", "-z").startswith(" M tracked.txt")
    assert runner.changed_paths(root) == ["tracked.txt"]


def test_accumulation_rejects_rewriting_or_deleting_prior_rows(tmp_path):
    root = tmp_path / "repo"
    init_repository(root)
    path = "data/market_index_history.csv"
    (root / "data").mkdir()
    (root / path).write_text("date,close\n20261210,100\n")
    runner.git(root, "add", ".")
    runner.git(root, "commit", "-m", "history")
    (root / path).write_text("date,close\n20261210,100\n20261211,101\n")
    runner.validate_accumulation(root, [path], "20261211")
    (root / path).write_text("date,close\n20261210,999\n20261211,101\n")
    with pytest.raises(ValueError, match="rewrite/drop"):
        runner.validate_accumulation(root, [path], "20261211")
    (root / path).write_text("date,close\n20261209,99\n20261210,100\n20261211,101\n")
    with pytest.raises(ValueError, match="backfill dates"):
        runner.validate_accumulation(root, [path], "20261211")


def test_year_adapter_retains_emergency_source_and_fails_closed(tmp_path, monkeypatch):
    from scripts import market_session_calendar as calendar
    class FixedDatetime(adapter.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 12, 14, tzinfo=tz)
    monkeypatch.setattr(adapter, "datetime", FixedDatetime)
    seen = []
    def fetch(url, timeout):
        seen.append(url)
        if "response=json" in url:
            return calendar_payload()
        return b"official emergency payload"
    monkeypatch.setattr(calendar, "fetch_url_bytes", fetch)
    def refresh(root, **kwargs):
        projected = kwargs["fetch_bytes"](calendar.TWSE_ANNUAL_CALENDAR_URL, 10)
        assert json.loads(projected)[0]["Date"] == "1150101"
        assert kwargs["fetch_bytes"](calendar.DGPA_EMERGENCY_FEED_URL, 10) == b"official emergency payload"
        assert kwargs["write_files"] is False
        return {"market_status": "closed_emergency", "should_run_daily_pipeline": False}
    monkeypatch.setattr(calendar, "refresh_market_session_status", refresh)
    evidence = {}
    result = adapter.resolve(tmp_path)
    evidence.update(result)
    assert result["market_session"]["market_status"] == "closed_emergency"
    assert calendar.DGPA_EMERGENCY_FEED_URL in seen
    assert evidence["annual_calendar_raw_sha256"] == hashlib.sha256(calendar_payload()).hexdigest()
    monkeypatch.setattr(calendar, "refresh_market_session_status", lambda *a, **k: {
        "market_status": "unknown", "should_run_daily_pipeline": False,
        "reason_code": "official_source_unavailable"})
    monkeypatch.setattr(runner, "command", lambda *a, **k: json.dumps(adapter.resolve(tmp_path)))
    with pytest.raises(ValueError, match="blocked"):
        runner.market_target(tmp_path)


def test_tdcc_data_only_snapshot_requires_current_official_week(tmp_path, monkeypatch):
    from scripts import tdcc_weekly_data_readiness as readiness
    from scripts import validate_stock_data_only_tdcc as tdcc
    monkeypatch.setattr(readiness, "taipei_today", lambda: "20261214")
    report = readiness.build_readiness_report(as_of_date="20261214", official_dates=["20261204", "20261211"])
    latest = tmp_path / "output/latest"
    history = tmp_path / "output/history/tdcc"
    latest.mkdir(parents=True)
    history.mkdir(parents=True)
    (latest / "tdcc_weekly_data_readiness_latest.json").write_text(json.dumps(report))
    payload = "date,code,level\n" + "".join(f"20261211,{i:04d},1\n" for i in range(1000))
    for path in [history / "tdcc_latest_ratio_raw_20261211.csv", history / "tdcc_holder_ratio_20261211.csv",
                 latest / "tdcc_holder_ratio_latest.csv"]:
        path.write_text(payload)
    assert tdcc.validate(tmp_path) == "20261211"
    (latest / "tdcc_holder_ratio_latest.csv").write_text(payload.replace("20261211", "20261204"))
    with pytest.raises(ValueError, match="date mismatch"):
        tdcc.validate(tmp_path)


@pytest.mark.parametrize("overlap", [False, True])
def test_forward_publish_preserves_moving_main_and_rejects_actual_overlap(tmp_path, overlap):
    root = tmp_path / "repo"
    init_repository(root)
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "--bare", str(remote)], check=True, capture_output=True)
    runner.git(root, "remote", "add", "origin", str(remote))
    runner.git(root, "push", "origin", "HEAD:main")
    other = tmp_path / "other"
    subprocess.run(["git", "clone", "-b", "main", str(remote), str(other)], check=True, capture_output=True)
    runner.git(other, "config", "user.name", "fixture")
    runner.git(other, "config", "user.email", "fixture@example.invalid")
    path = "new-data.csv"
    (other / (path if overlap else "unrelated.txt")).write_text("remote")
    runner.git(other, "add", ".")
    runner.git(other, "commit", "-m", "concurrent")
    runner.git(other, "push", "origin", "HEAD:main")
    previous = runner.git(other, "rev-parse", "HEAD")
    (root / path).write_text("verified")
    evidence = tmp_path / "evidence"
    evidence.mkdir()
    report = {"component": "price", "target": "20261211", "paths": [path],
              "sha256": {path: hashlib.sha256(b"verified").hexdigest()}}
    if overlap:
        with pytest.raises(ValueError, match="overlaps"):
            runner.publish(root, report, evidence)
        assert runner.git(other, "ls-remote", "origin", "refs/heads/main").startswith(previous)
    else:
        commit = runner.publish(root, report, evidence)
        assert runner.git(root, "show", f"{commit}:unrelated.txt") == "remote"
        assert runner.git(root, "show", f"{commit}:{path}") == "verified"
        assert runner.git(root, "rev-parse", f"{commit}^") == previous


def test_publication_rejects_extra_staged_files(tmp_path):
    root = tmp_path / "repo"
    init_repository(root)
    (root / "tracked.txt").write_text("unexpected")
    runner.git(root, "add", "tracked.txt")
    (root / "source.csv").write_text("verified")
    with pytest.raises(ValueError, match="actual staged"):
        runner.publish(root, {"paths": ["source.csv"]}, tmp_path)
