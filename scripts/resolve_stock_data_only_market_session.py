"""Official-price-owned CLI for the data-only market-session adapter."""
from __future__ import annotations
import argparse
import hashlib
import json
from pathlib import Path
import re
import sys
from datetime import datetime
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

def require(condition, message):
    if not condition:
        raise ValueError(message)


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


def resolve(root: Path) -> dict:
    evidence = {}
    from scripts import market_session_calendar as calendar
    year = datetime.now(ZoneInfo("Asia/Taipei")).year
    endpoint = f"https://www.twse.com.tw/holidaySchedule/holidaySchedule?response=json&date={year}0101"

    def fetch(url, timeout):
        if url == calendar.TWSE_ANNUAL_CALENDAR_URL:
            raw = calendar.fetch_url_bytes(endpoint, timeout)
            if evidence is not None:
                evidence.update(annual_calendar_url=endpoint,
                                annual_calendar_raw_sha256=hashlib.sha256(raw).hexdigest())
            try:
                return annual_calendar_projection(raw, year)
            except (ValueError, TypeError, KeyError) as exc:
                evidence["annual_calendar_adapter_error"] = str(exc)
                # Keep the existing bounded fetch+parse retry unit. An invalid
                # projection never falls through as unvalidated source rows.
                return json.dumps([{"data_only_adapter_error": str(exc)}]).encode("utf-8")
        return calendar.fetch_url_bytes(url, timeout)

    state = calendar.refresh_market_session_status(root, phase="preflight", write_files=False,
                                                   fetch_bytes=fetch)
    annual = state.setdefault("official_sources", {}).setdefault("twse_annual_calendar", {})
    annual.update(url=endpoint, adapter="data_only_year_specific_twse_table",
                  raw_source_sha256=evidence.get("annual_calendar_raw_sha256", ""))
    if evidence is not None:
        evidence["market_session"] = state
    evidence["calendar_year"] = year
    return evidence


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo-root", type=Path, default=Path("."))
    parser.add_argument("--confirm-price-date", default="")
    args = parser.parse_args()
    if args.confirm_price_date:
        from scripts.market_session_calendar import read_official_price_confirmation
        confirmed, confirmation, reason = read_official_price_confirmation(args.repo_root, args.confirm_price_date)
        require(confirmed, f"official price payload confirmation failed: {reason}")
        result = {"confirmed": confirmed, "confirmation": confirmation, "reason": reason}
    else:
        result = resolve(args.repo_root)
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
