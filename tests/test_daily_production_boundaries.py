from __future__ import annotations

import csv
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from collections import defaultdict

import pytest

from scripts import stage_daily_latest_mirrors
from scripts import capture_daily_price_diagnostics as price_diagnostics
from scripts import validate_apps_script_workflow_triggers
from scripts import validate_daily_production_boundaries as boundaries
from scripts import validate_daily_staged_paths
from scripts import validate_research_production_boundaries


ROOT = Path(__file__).resolve().parents[1]
BUNDLED_NODE = Path(r"C:\Users\p4693\.cache\codex-runtimes\codex-primary-runtime\dependencies\node\bin\node.exe")


def price_recovery_steps():
    import yaml
    workflow = yaml.safe_load(boundaries.DAILY_WORKFLOW.read_text(encoding="utf-8"))
    return {step["name"]: step for step in workflow["jobs"]["daily-full-pipeline"]["steps"]}


def test_official_price_fetch_recovery_workflow_contract():
    steps = price_recovery_steps()
    initial = steps["Fetch latest official daily price"]
    repair = steps["Repair missing daily price source files"]
    upload = steps["Upload daily price source recovery evidence"]
    assert initial["id"] == "official_price_fetch"
    assert initial["continue-on-error"] is True
    assert initial["timeout-minutes"] == 9
    assert repair["timeout-minutes"] == 12
    assert not repair.get("continue-on-error", False)
    assert repair["if"] == initial["if"] == "env.RECOVERY_SOURCE_BUNDLE_COMMIT_SHA == ''"
    assert repair["env"]["INITIAL_FETCH_OUTCOME"] == "${{ steps.official_price_fetch.outcome }}"
    for step in (initial, repair):
        assert step["env"]["OFFICIAL_PRICE_TARGET_DATE"] == "${{ needs.market-session-preflight.outputs.expected_main_price_date }}"
        assert step["env"]["OFFICIAL_PRICE_FETCH_MAX_SECONDS"] == "480"
        assert step["run"].count("python fetch_official_daily_price.py") == 1
    assert "--max-repair-dates 3" in repair["run"]
    assert "--retries 2" in repair["run"]
    assert upload["if"] == "always()"
    assert upload["continue-on-error"] is True
    assert upload["with"]["path"] == "${{ runner.temp }}/daily-price-source-recovery/"
    assert not steps["Verify open-confirmed target date"].get("continue-on-error", False)
    for name in ("Build per-stock price history", "Run daily stock monitor"):
        assert "always()" not in steps[name].get("if", "")


def test_official_price_diagnostics_preserve_failure_without_stale_reports(tmp_path, monkeypatch):
    root = tmp_path / "repo"
    root.mkdir()
    old = root / "output/latest/daily_price_source_recovery_latest.json"
    old.parent.mkdir(parents=True)
    old.write_text('{"status":"pass","required_end_date":"20260911"}')
    monkeypatch.setenv("GITHUB_RUN_ID", "34838047802")
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "1")
    monkeypatch.setenv("GITHUB_SHA", "a" * 40)
    monkeypatch.setenv("EXPECTED_MAIN_PRICE_DATE", "20260914")
    evidence = tmp_path / "evidence"
    program = (
        "from pathlib import Path; import sys; "
        "p=Path('output/latest/official_price_fetch_latest.json'); "
        "p.write_text(sys.argv[1]); "
        "p.with_suffix('.md').write_text(sys.argv[1]); "
        "d=Path('output/debug/official_price_fetch_debug_latest.md'); "
        "d.parent.mkdir(parents=True, exist_ok=True); d.write_text(sys.argv[1]); "
        "print(sys.argv[1]); sys.exit(int(sys.argv[2]))"
    )
    assert price_diagnostics.capture(root, evidence, "initial-fetch", [sys.executable, "-c", program, "HTTP/parse/stale failure", "1"]) == 1
    assert price_diagnostics.capture(root, evidence, "recovery-fetch", [sys.executable, "-c", program, "full-market success", "0"]) == 0
    for path in price_diagnostics.DIAGNOSTIC_PATHS[:3]:
        assert (evidence / "initial-fetch" / path).read_text() == "HTTP/parse/stale failure"
        assert (evidence / "recovery-fetch" / path).read_text() == "full-market success"
    record = json.loads((evidence / "initial-fetch/attempt.json").read_text())
    assert record["github_run_id"] == "34838047802"
    assert record["expected_main_price_date"] == "20260914"
    assert record["exit_code"] == 1
    assert record["files"][old.relative_to(root).as_posix()]["written_this_attempt"] is False
    assert not (evidence / "initial-fetch" / old.relative_to(root)).exists()
    assert "HTTP/parse/stale failure" in (evidence / "initial-fetch/command.log").read_text()


@pytest.mark.parametrize("initial_exit,recovery_exit,repair_exit,fetch_count,expected_exit", [(0, 0, 0, 1, 0), (1, 0, 0, 2, 0), (1, 1, 0, 2, 1), (1, 0, 1, 2, 1)])
def test_official_price_fetch_recovery_executes_bounded_real_shell(tmp_path, initial_exit, recovery_exit, repair_exit, fetch_count, expected_exit):
    bash = shutil.which("bash")
    if not bash and Path("C:/Program Files/Git/bin/bash.exe").exists():
        bash = "C:/Program Files/Git/bin/bash.exe"
    if not bash:
        pytest.skip("bash is required to exercise GitHub's actual shell contract")
    root = tmp_path / "repo"
    (root / "scripts").mkdir(parents=True)
    shutil.copyfile(price_diagnostics.__file__, root / "scripts/capture_daily_price_diagnostics.py")
    (root / "fetch_official_daily_price.py").write_text(
        "from pathlib import Path\nimport os, sys\np=Path('fetch-count')\n"
        "n=int(p.read_text())+1 if p.exists() else 1\np.write_text(str(n))\n"
        "assert os.environ['OFFICIAL_PRICE_TARGET_DATE']=='20260914'\n"
        "print('current-fetch-attempt', n)\n"
        "sys.exit(int(os.environ['INITIAL_EXIT' if n==1 else 'RECOVERY_EXIT']))\n"
    )
    (root / "scripts/repair_missing_daily_price_files.py").write_text(
        "from pathlib import Path\nimport os, sys\nPath('repair-called').write_text('yes')\n"
        "sys.exit(int(os.environ['REPAIR_EXIT']))\n"
    )
    steps = price_recovery_steps()
    env = dict(os.environ, RUNNER_TEMP=str(tmp_path / "runner"), OFFICIAL_PRICE_TARGET_DATE="20260914", EXPECTED_MAIN_PRICE_DATE="20260914", INITIAL_EXIT=str(initial_exit), RECOVERY_EXIT=str(recovery_exit), REPAIR_EXIT=str(repair_exit))
    initial = subprocess.run([bash, "--noprofile", "--norc", "-eo", "pipefail", "-c", steps["Fetch latest official daily price"]["run"]], cwd=root, env=env, capture_output=True, text=True)
    assert initial.returncode == initial_exit, initial.stderr
    # GitHub conclusion=success (continue-on-error) preserves outcome=failure.
    env["INITIAL_FETCH_OUTCOME"] = "failure" if initial.returncode else "success"
    repair = subprocess.run([bash, "--noprofile", "--norc", "-eo", "pipefail", "-c", steps["Repair missing daily price source files"]["run"] + "\nprintf allowed > downstream-allowed\n"], cwd=root, env=env, capture_output=True, text=True)
    assert repair.returncode == expected_exit, repair.stderr
    assert int((root / "fetch-count").read_text()) == fetch_count
    assert (root / "downstream-allowed").exists() is (expected_exit == 0)
    if initial_exit and recovery_exit:
        assert not (root / "repair-called").exists()


@pytest.mark.parametrize("saved,full,phase,status,accepted", [("20260914", True, "confirm", "open_confirmed", True), ("20260911", True, "confirm", "open_confirmed", False), ("20260914", False, "confirm", "open_confirmed", False), ("20260914", True, "preflight", "open_confirmed", False), ("20260914", True, "confirm", "unknown", False)])
def test_official_price_fetch_recovery_rejects_stale_partial_or_unconfirmed(tmp_path, saved, full, phase, status, accepted):
    latest = tmp_path / "output/latest"
    latest.mkdir(parents=True)
    (latest / "official_price_fetch_latest.json").write_text(json.dumps({"saved_price_date": saved, "full_market_ok": full}))
    (latest / "market_session_status_latest.json").write_text(json.dumps({"phase": phase, "market_status": status, "market_session_date": "20260914", "expected_main_price_date": "20260914"}))
    code = price_recovery_steps()["Verify open-confirmed target date"]["run"].split("\n", 1)[1].rsplit("\nPY", 1)[0]
    result = subprocess.run([sys.executable, "-c", code], cwd=tmp_path, env=dict(os.environ, EXPECTED_MAIN_PRICE_DATE="20260914"), capture_output=True, text=True)
    assert (result.returncode == 0) is accepted, result.stderr


def replace_workflow_step_literal(
    text: str,
    step_name: str,
    old: str,
    new: str,
) -> str:
    block = boundaries.workflow_step_block(text, step_name)
    assert block
    assert old in block
    mutated_block = block.replace(old, new, 1)
    return text.replace(block, mutated_block, 1)


def replace_apps_script_function_literal(
    text: str,
    function_name: str,
    old: str,
    new: str,
) -> str:
    body = validate_apps_script_workflow_triggers.extract_gas_function_body(
        text, function_name
    )
    assert old in body
    mutated_body = body.replace(old, new, 1)
    return text.replace(body, mutated_body, 1)


def run_fixture_git(repo: Path, *args: str) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        ["git", "-c", "core.autocrlf=false", *args],
        cwd=repo,
        check=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )


def fixture_git_sha(repo: Path, ref: str = "HEAD") -> str:
    return run_fixture_git(repo, "rev-parse", ref).stdout.decode("ascii").strip()


def fixture_git_nul_paths(repo: Path, *args: str) -> set[str]:
    return {
        item.decode("utf-8", errors="strict")
        for item in run_fixture_git(repo, *args).stdout.split(b"\0")
        if item
    }


def fixture_write_paths(repo: Path) -> set[str]:
    return set().union(
        fixture_git_nul_paths(
            repo,
            "diff",
            "--cached",
            "--name-only",
            "--no-renames",
            "-z",
        ),
        fixture_git_nul_paths(
            repo,
            "diff",
            "--name-only",
            "--no-renames",
            "-z",
        ),
        fixture_git_nul_paths(
            repo,
            "ls-files",
            "--others",
            "--exclude-standard",
            "-z",
        ),
    )


def initialize_moving_main_fixture(repo: Path) -> str:
    repo.mkdir()
    run_fixture_git(repo, "init", "--quiet")
    run_fixture_git(repo, "config", "user.name", "Daily Publish Test")
    run_fixture_git(repo, "config", "user.email", "daily-publish-test@example.invalid")
    (repo / "tracked.txt").write_text("base\n", encoding="utf-8")
    run_fixture_git(repo, "add", "--", "tracked.txt")
    run_fixture_git(repo, "commit", "--quiet", "-m", "base")
    return fixture_git_sha(repo)


def create_remote_main_commit(
    repo: Path,
    base_sha: str,
    path: str,
    content: str,
) -> str:
    run_fixture_git(repo, "switch", "--quiet", "-c", "remote-main", base_sha)
    target = repo / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    run_fixture_git(repo, "add", "--", path)
    run_fixture_git(repo, "commit", "--quiet", "-m", "remote main")
    remote_sha = fixture_git_sha(repo)
    run_fixture_git(repo, "switch", "--quiet", "-c", "local-publish", base_sha)
    return remote_sha


def test_daily_authority_snapshot_and_nonoverlap_publish_contract() -> None:
    daily_text = boundaries.DAILY_WORKFLOW.read_text(encoding="utf-8")

    assert boundaries.validate_daily_authority_snapshot_publish_contract(daily_text) == []
    assert boundaries.validate_daily_readme_publish_contract(daily_text) == []

    missing_final_revision = daily_text.replace(
        "Publish final immutable freshness snapshot revision",
        "Publish stale freshness snapshot revision",
        1,
    )
    errors = boundaries.validate_daily_authority_snapshot_publish_contract(
        missing_final_revision
    )
    assert any("publish/final snapshot order" in error for error in errors)

    global_main_pin = daily_text.replace(
        'if [ "$CURRENT_HEAD" != "$PREFLIGHT_SOURCE_SHA" ]; then',
        'if [ "$CURRENT_HEAD" != "$PREFLIGHT_SOURCE_SHA" ] || '
        '[ "$REMOTE_MAIN" != "$PREFLIGHT_SOURCE_SHA" ]; then',
        1,
    )
    errors = boundaries.validate_daily_authority_snapshot_publish_contract(
        global_main_pin
    )
    assert any("globally equal" in error for error in errors)

    unbounded_publish = daily_text.replace(
        "for push_attempt in 1 2 3",
        "while true",
        1,
    )
    errors = boundaries.validate_daily_authority_snapshot_publish_contract(
        unbounded_publish
    )
    assert any("bound non-force push retries" in error for error in errors)


@pytest.mark.parametrize(
    ("old", "new", "expected_error"),
    (
        (
            "if ! fetch_artifact_main_bounded; then",
            'git fetch origin "$TARGET_BRANCH"',
            "transient fetch failure",
        ),
        (
            "fetch_artifact_main_bounded &&",
            "true &&",
            "final bounded remote verification",
        ),
        (
            'if git push origin "HEAD:$TARGET_BRANCH"; then',
            'git push origin "HEAD:$TARGET_BRANCH" || true\n              if true; then',
            "linearization point",
        ),
        (
            'git diff --cached --name-only --no-renames -z > "$staged_paths_file"',
            'git diff --cached --name-only -z > "$staged_paths_file"',
            "staged renames",
        ),
        (
            'git diff --name-only --no-renames -z > "$unstaged_paths_file"',
            'git diff --name-only -z > "$unstaged_paths_file"',
            "tracked unstaged writes",
        ),
        (
            'git ls-files --others --exclude-standard -z > "$untracked_paths_file"',
            'git ls-files --others -z > "$untracked_paths_file"',
            "nonignored untracked writes",
        ),
        (
            'python - "$comparison_base" "$remote_head" "$write_paths_file"',
            'python - "$comparison_base" "$remote_head" "$staged_paths_file"',
            "full write-path union",
        ),
        (
            "for source in sys.argv[1:4]",
            "for source in sys.argv[1:3]",
            "all three write-path sources",
        ),
        (
            '["git", "diff", "--name-only", "--no-renames", "-z", sys.argv[1], sys.argv[2], "--"]',
            '["git", "diff", "--name-only", "-z", sys.argv[1], sys.argv[2], "--"]',
            "pinned-source-to-current-main paths",
        ),
        (
            "git add data/daily_price/ data/stock_price_history/",
            "git add data/daily_price/ data/stock_price_history/ || true",
            "price-history staging failures",
        ),
    ),
)
def test_daily_artifact_publish_contract_rejects_runtime_failure_regressions(
    old: str,
    new: str,
    expected_error: str,
) -> None:
    daily_text = boundaries.DAILY_WORKFLOW.read_text(encoding="utf-8")
    errors = boundaries.validate_daily_authority_snapshot_publish_contract(
        replace_workflow_step_literal(
            daily_text,
            "Commit report artifacts, packets, and rules first",
            old,
            new,
        )
    )

    assert any(expected_error in error for error in errors)


@pytest.mark.parametrize(
    ("old", "new", "expected_error"),
    (
        (
            "if ! fetch_readme_main_bounded; then",
            'git fetch origin "$TARGET_BRANCH"',
            "transient fetch failure",
        ),
        (
            "fetch_readme_main_bounded &&",
            "true &&",
            "final bounded remote verification",
        ),
        (
            'if git push origin "HEAD:$TARGET_BRANCH"; then',
            'git push origin "HEAD:$TARGET_BRANCH" || true\n              if true; then',
            "linearization point",
        ),
        (
            '["git", "diff", "--name-only", "--no-renames", "-z", sys.argv[1], sys.argv[2], "--"]',
            '["git", "diff", "--name-only", "-z", sys.argv[1], sys.argv[2], "--"]',
            "moving-main changes",
        ),
        (
            'git diff --name-only --no-renames -z > "$unstaged_paths_file"',
            'git diff --name-only -z > "$unstaged_paths_file"',
            "tracked unstaged writes",
        ),
        (
            'git ls-files --others --exclude-standard -z > "$untracked_paths_file"',
            'git ls-files --others -z > "$untracked_paths_file"',
            "nonignored untracked writes",
        ),
        (
            'python - "$comparison_base" "$remote_head" "$write_paths_file"',
            'python - "$comparison_base" "$remote_head" "$staged_paths_file"',
            "full write-path union",
        ),
    ),
)
def test_daily_readme_publish_contract_rejects_runtime_failure_regressions(
    old: str,
    new: str,
    expected_error: str,
) -> None:
    daily_text = boundaries.DAILY_WORKFLOW.read_text(encoding="utf-8")
    errors = boundaries.validate_daily_readme_publish_contract(
        replace_workflow_step_literal(
            daily_text,
            "Commit readme and publish check",
            old,
            new,
        )
    )

    assert any(expected_error in error for error in errors)


@pytest.mark.parametrize(
    ("step_name", "required_path", "validator_fn"),
    (
        (
            "Commit report artifacts, packets, and rules first",
            "docs/latest/company_industry_snapshot_latest.csv",
            boundaries.validate_daily_authority_snapshot_publish_contract,
        ),
        (
            "Commit report artifacts, packets, and rules first",
            "docs/latest/stock_price_history_manifest.csv",
            boundaries.validate_daily_authority_snapshot_publish_contract,
        ),
        (
            "Commit report artifacts, packets, and rules first",
            "docs/latest/stock_theme_authorized_seed_preview_latest.csv",
            boundaries.validate_daily_authority_snapshot_publish_contract,
        ),
        (
            "Commit report artifacts, packets, and rules first",
            "docs/latest/stock_theme_taxonomy_validation_latest.json",
            boundaries.validate_daily_authority_snapshot_publish_contract,
        ),
        (
            "Commit report artifacts, packets, and rules first",
            "output/history/daily_candidates/daily_candidate_signal_log.csv",
            boundaries.validate_daily_authority_snapshot_publish_contract,
        ),
        (
            "Commit readme and publish check",
            "docs/latest/daily_candidate_two_line_view_latest.csv",
            boundaries.validate_daily_readme_publish_contract,
        ),
        (
            "Commit readme and publish check",
            "docs/latest/daily_theme_leadership_latest.md",
            boundaries.validate_daily_readme_publish_contract,
        ),
        (
            "Commit readme and publish check",
            "docs/rules/rules_index_latest.md",
            boundaries.validate_daily_readme_publish_contract,
        ),
        (
            "Commit readme and publish check",
            '"docs/history/reports/${SNAPSHOT_REPORT_DATE}_READ_ME_FIRST_DAILY_REPORT.txt"',
            boundaries.validate_daily_readme_publish_contract,
        ),
        (
            "Commit readme and publish check",
            '"output/history/reports/${SNAPSHOT_REPORT_DATE}_READ_ME_FIRST_DAILY_REPORT.txt"',
            boundaries.validate_daily_readme_publish_contract,
        ),
    ),
)
def test_daily_publish_contract_requires_generated_runtime_staging(
    step_name: str,
    required_path: str,
    validator_fn,
) -> None:
    daily_text = boundaries.DAILY_WORKFLOW.read_text(encoding="utf-8")
    mutated = replace_workflow_step_literal(
        daily_text,
        step_name,
        required_path,
        "REMOVED_REQUIRED_RUNTIME_STAGE_PATH",
    )

    errors = validator_fn(mutated)

    assert any("must stage" in error for error in errors)


@pytest.mark.parametrize(
    ("step_name", "forbidden_path", "validator_fn", "expected_error"),
    (
        (
            "Commit report artifacts, packets, and rules first",
            "docs/latest/daily_signal_performance_weekly_latest.pdf",
            boundaries.validate_daily_authority_snapshot_publish_contract,
            "research-owned",
        ),
        (
            "Commit report artifacts, packets, and rules first",
            "output/debug/warrant_fetch_debug_latest.csv",
            boundaries.validate_daily_authority_snapshot_publish_contract,
            "diagnostic output",
        ),
        (
            "Commit readme and publish check",
            "data/market_abnormal_status/20260821_twse_attention.csv",
            boundaries.validate_daily_readme_publish_contract,
            "wall-date market-abnormal raw",
        ),
        (
            "Commit readme and publish check",
            "output/history/market_abnormal_status/market_abnormal_status_history.csv",
            boundaries.validate_daily_readme_publish_contract,
            "wall-date market-abnormal history",
        ),
    ),
)
def test_daily_publish_contract_rejects_unowned_runtime_staging(
    step_name: str,
    forbidden_path: str,
    validator_fn,
    expected_error: str,
) -> None:
    daily_text = boundaries.DAILY_WORKFLOW.read_text(encoding="utf-8")
    block = boundaries.workflow_step_block(daily_text, step_name)
    assert block
    mutated_block = block.replace("        run: |", f"        run: |\n          git add -- {forbidden_path}", 1)

    errors = validator_fn(daily_text.replace(block, mutated_block, 1))

    assert any(expected_error in error for error in errors)


@pytest.mark.parametrize(
    ("step_name", "old", "new", "expected_error"),
    (
        (
            "Fetch market abnormal status",
            'python scripts/fetch_market_abnormal_status.py --target-date "$EXPECTED_MAIN_PRICE_DATE"',
            "python scripts/fetch_market_abnormal_status.py",
            "expected main price date",
        ),
        (
            "Fetch market abnormal status",
            'python scripts/fetch_market_abnormal_status.py --target-date "$EXPECTED_MAIN_PRICE_DATE"',
            'python scripts/fetch_market_abnormal_status.py --target-date "$EXPECTED_MAIN_PRICE_DATE" || true',
            "fail closed",
        ),
        (
            "Commit report artifacts, packets, and rules first",
            'git add -- "data/market_abnormal_status/bundles/${EXPECTED_MAIN_PRICE_DATE}/"',
            "true # removed exact-target market-abnormal bundle staging",
            "must stage the exact-target market-abnormal bundle",
        ),
        (
            "Commit report artifacts, packets, and rules first",
            "git add -- output/history/market_abnormal_status/market_abnormal_status_history.csv",
            "true # removed target-keyed market-abnormal history staging",
            "must stage target-keyed market-abnormal history",
        ),
        (
            "Commit report artifacts, packets, and rules first",
            "output/latest/market_abnormal_status_latest.md",
            "REMOVED_MARKET_ABNORMAL_OUTPUT_MARKDOWN",
            "must stage the exact-target market-abnormal latest Markdown",
        ),
        (
            "Commit report artifacts, packets, and rules first",
            "docs/latest/market_abnormal_status_latest.csv",
            "REMOVED_MARKET_ABNORMAL_DOCS_CSV",
            "must stage the exact-target market-abnormal docs CSV mirror",
        ),
        (
            "Commit report artifacts, packets, and rules first",
            'git add -- "data/market_abnormal_status/bundles/${EXPECTED_MAIN_PRICE_DATE}/"',
            'git add -- "data/market_abnormal_status/bundles/${EXPECTED_MAIN_PRICE_DATE}/" || true',
            "must not ignore exact-target market-abnormal bundle",
        ),
        (
            "Commit report artifacts, packets, and rules first",
            'git add -- "data/market_abnormal_status/bundles/${EXPECTED_MAIN_PRICE_DATE}/"',
            'git add -- "data/market_abnormal_status/bundles/20260821/"',
            "must not hard-code a wall-date",
        ),
    ),
)
def test_daily_market_abnormal_target_lineage_contract_rejects_mutations(
    step_name: str,
    old: str,
    new: str,
    expected_error: str,
) -> None:
    daily_text = boundaries.DAILY_WORKFLOW.read_text(encoding="utf-8")
    mutated = replace_workflow_step_literal(daily_text, step_name, old, new)

    errors = boundaries.validate_daily_authority_snapshot_publish_contract(mutated)

    assert any(expected_error in error for error in errors)


@pytest.mark.parametrize(
    ("injected_key", "expected_error"),
    (
        ("if: false", "must be unconditional"),
        ("continue-on-error: true", "explicit false"),
        ("continue-on-error: ${{ github.event_name == 'workflow_dispatch' }}", "explicit false"),
    ),
)
def test_daily_market_abnormal_fetch_step_cannot_skip_or_ignore_failure(
    injected_key: str,
    expected_error: str,
) -> None:
    daily_text = boundaries.DAILY_WORKFLOW.read_text(encoding="utf-8")
    block = boundaries.workflow_step_block(daily_text, "Fetch market abnormal status")
    marker = "      - name: Fetch market abnormal status"
    mutated_block = block.replace(marker, f"{marker}\n        {injected_key}", 1)

    errors = boundaries.validate_daily_authority_snapshot_publish_contract(
        daily_text.replace(block, mutated_block, 1)
    )

    assert any(expected_error in error for error in errors)


def test_publish_write_set_detects_tracked_unstaged_remote_overlap(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "tracked-overlap"
    base_sha = initialize_moving_main_fixture(repo)
    remote_sha = create_remote_main_commit(repo, base_sha, "tracked.txt", "remote\n")
    (repo / "tracked.txt").write_text("local generated write\n", encoding="utf-8")

    write_paths = fixture_write_paths(repo)
    remote_paths = fixture_git_nul_paths(
        repo,
        "diff",
        "--name-only",
        "--no-renames",
        "-z",
        base_sha,
        remote_sha,
        "--",
    )

    assert write_paths == {"tracked.txt"}
    assert remote_paths & write_paths == {"tracked.txt"}


def test_publish_write_set_detects_untracked_remote_add_overlap(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "untracked-overlap"
    base_sha = initialize_moving_main_fixture(repo)
    path = "generated/new-report.txt"
    remote_sha = create_remote_main_commit(repo, base_sha, path, "remote\n")
    target = repo / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("local generated write\n", encoding="utf-8")

    write_paths = fixture_write_paths(repo)
    remote_paths = fixture_git_nul_paths(
        repo,
        "diff",
        "--name-only",
        "--no-renames",
        "-z",
        base_sha,
        remote_sha,
        "--",
    )

    assert write_paths == {path}
    assert remote_paths & write_paths == {path}


def test_publish_write_set_allows_nonoverlap_merge_with_dirty_worktree(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "dirty-nonoverlap"
    base_sha = initialize_moving_main_fixture(repo)
    remote_sha = create_remote_main_commit(
        repo,
        base_sha,
        "remote-only.txt",
        "remote\n",
    )
    (repo / "tracked.txt").write_text("local generated write\n", encoding="utf-8")
    (repo / "local-untracked.txt").write_text("local untracked write\n", encoding="utf-8")

    write_paths = fixture_write_paths(repo)
    remote_paths = fixture_git_nul_paths(
        repo,
        "diff",
        "--name-only",
        "--no-renames",
        "-z",
        base_sha,
        remote_sha,
        "--",
    )
    assert write_paths == {"local-untracked.txt", "tracked.txt"}
    assert remote_paths & write_paths == set()

    run_fixture_git(repo, "merge", "--no-edit", "remote-main")

    assert (repo / "tracked.txt").read_text(encoding="utf-8") == "local generated write\n"
    assert (repo / "local-untracked.txt").read_text(encoding="utf-8") == "local untracked write\n"
    assert (repo / "remote-only.txt").read_text(encoding="utf-8") == "remote\n"


def test_publish_staged_rename_write_set_preserves_old_and_new_paths(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "staged-rename"
    initialize_moving_main_fixture(repo)
    run_fixture_git(repo, "mv", "tracked.txt", "renamed.txt")

    assert fixture_git_nul_paths(
        repo,
        "diff",
        "--cached",
        "--name-only",
        "--no-renames",
        "-z",
    ) == {"tracked.txt", "renamed.txt"}


def test_daily_readme_publish_contract_rejects_duplicate_pages_dispatch() -> None:
    daily_text = boundaries.DAILY_WORKFLOW.read_text(encoding="utf-8")
    mutated = daily_text + "\n      - name: Dispatch and wait for GitHub Pages deploy\n"

    errors = boundaries.validate_daily_readme_publish_contract(mutated)

    assert any("duplicate Pages run" in error for error in errors)


def test_daily_readme_publish_contract_rejects_actions_write_permission() -> None:
    daily_text = boundaries.DAILY_WORKFLOW.read_text(encoding="utf-8")
    assert "  actions: read" in daily_text
    mutated = daily_text.replace("  actions: read", "  actions: write", 1)

    errors = boundaries.validate_daily_readme_publish_contract(mutated)

    assert any("actions: write" in error for error in errors)


@pytest.mark.parametrize(
    ("step_name", "success_var", "fetch_helper", "validator_fn"),
    (
        (
            "Commit report artifacts, packets, and rules first",
            "publish_succeeded",
            "fetch_artifact_main_bounded",
            boundaries.validate_daily_authority_snapshot_publish_contract,
        ),
        (
            "Commit readme and publish check",
            "readme_publish_succeeded",
            "fetch_readme_main_bounded",
            boundaries.validate_daily_readme_publish_contract,
        ),
    ),
)
def test_daily_publish_contract_requires_ack_loss_proof_after_push_loop(
    step_name: str,
    success_var: str,
    fetch_helper: str,
    validator_fn,
) -> None:
    daily_text = boundaries.DAILY_WORKFLOW.read_text(encoding="utf-8")
    block = boundaries.workflow_step_block(daily_text, step_name)
    proof_start = block.index(f'            if [ "${success_var}" != true ] &&')
    terminal_start = block.index(
        f'            if [ "${success_var}" != true ]; then',
        proof_start,
    )
    proof = block[proof_start:terminal_start]
    without_proof = block[:proof_start] + block[terminal_start:]
    loop_start = without_proof.index("            for push_attempt in 1 2 3; do")
    mutated_block = without_proof[:loop_start] + proof + without_proof[loop_start:]
    mutated = daily_text.replace(block, mutated_block, 1)

    errors = validator_fn(mutated)

    assert any("missing workflow marker" in error for error in errors)
    assert fetch_helper in proof


def resolve_test_node() -> str:
    node = shutil.which("node")
    if node:
        return node
    assert BUNDLED_NODE.exists(), "Bundled Node.js is required to execute the Apps Script behavioral test"
    return str(BUNDLED_NODE)
DAILY_DECISION_LAYER_FIELDS = [
    "decision_priority",
    "trade_decision",
    "action_rating",
    "entry_style",
    "position_sizing",
    "decision_score",
    "daily_candidate_decision",
]
DAILY_OPERATION_CONCLUSION_PHRASES = [
    "推薦可買",
    "可買候選",
    "買進條件",
    "不買條件",
    "目前不買",
    "條件式買進",
    "買進後",
    "先不買",
    "排除買進",
]


def _collect_workflow_validation_steps(file_path: Path) -> tuple[dict[str, list[int]], dict[str, list[int]]]:
    installs_by_job: dict[str, list[int]] = defaultdict(list)
    validator_steps_by_job: dict[str, list[int]] = defaultdict(list)

    lines = file_path.read_text(encoding="utf-8").splitlines()
    in_jobs_block = False
    in_steps_block = False
    current_job: str | None = None
    current_step_index = 0
    current_step_is_install = False

    for raw_line in lines:
        line = raw_line.rstrip("\n")
        if line.startswith("jobs:"):
            in_jobs_block = True
            continue

        if in_jobs_block and line.startswith("  ") and not line.startswith("    "):
            if line.rstrip().endswith(":") and line.strip() != "jobs:":
                current_job = line.strip()[:-1]
                in_steps_block = False
            else:
                current_job = None
                in_steps_block = False
            continue

        if line.startswith("    steps:") and current_job is not None:
            in_steps_block = True
            continue

        if not in_steps_block or current_job is None:
            continue

        if line.startswith("      - name:"):
            current_step_index += 1
            current_step_is_install = line.split(":", 1)[1].strip() == "Install dependencies"
            continue

        if current_step_is_install and "pip install" in line:
            if current_step_index not in installs_by_job[current_job]:
                installs_by_job[current_job].append(current_step_index)

        if "python scripts/validate_daily_production_boundaries.py" in line:
            validator_steps_by_job[current_job].append(current_step_index)

    return installs_by_job, validator_steps_by_job


@pytest.mark.parametrize(
    "workflow_file",
    [
        ".github/workflows/daily_full_pipeline.yml",
    ],
)
def test_workflow_dependency_install_precedes_boundary_validator(
    workflow_file: str,
) -> None:
    workflow_path = ROOT / workflow_file
    installs_by_job, validator_steps_by_job = _collect_workflow_validation_steps(workflow_path)

    assert validator_steps_by_job, f"{workflow_path} missing validate_daily_production_boundaries.py"

    for job, validator_steps in validator_steps_by_job.items():
        for validator_step_index in validator_steps:
            install_before = [idx for idx in installs_by_job[job] if idx < validator_step_index]
            assert install_before, (
                f"{workflow_path} job={job}: no Install dependencies step before validator step "
                f"{validator_step_index}"
            )


def test_daily_production_boundary_validator_passes_current_repo() -> None:
    assert boundaries.main() == 0


def test_runtime_critical_mode_passes_current_repo() -> None:
    assert boundaries.main(["--runtime-critical-only"]) == 0


@pytest.mark.parametrize(
    "command",
    boundaries.RETIRED_DAILY_HISTORICAL_DIAGNOSTIC_COMMANDS,
)
def test_runtime_critical_mode_rejects_retired_historical_diagnostic_command(
    command: str,
) -> None:
    text = boundaries.read_text(boundaries.DAILY_WORKFLOW)
    marker = "      - name: Validate catalyst layer\n        run: |\n"
    mutated = text.replace(marker, f"{marker}          {command}\n", 1)

    errors = boundaries.validate_daily_runtime_critical_contracts(mutated)

    assert any("retired historical diagnostic command" in error for error in errors)


@pytest.mark.parametrize(
    ("step_name", "old", "new", "expected_error"),
    (
        (
            "Publish and validate volume v2 audit-source snapshots",
            "validate_daily_published_model_snapshots.py --phase runtime",
            "validate_daily_published_model_snapshots.py",
            "snapshot",
        ),
        (
            "Build volume v2 lineage audit from published snapshots",
            "build_volume_v2_warrant_lineage_history_audit.py --phase runtime",
            "build_volume_v2_warrant_lineage_history_audit.py",
            "Volume v2",
        ),
        (
            "Build volume v2 lineage audit from published snapshots",
            "validate_volume_v2_warrant_lineage_history_audit.py --phase runtime",
            "validate_volume_v2_warrant_lineage_history_audit.py --phase runtime || true",
            "fail closed",
        ),
        (
            "Publish and validate post-audit daily model snapshots",
            "          python scripts/validate_daily_canonical_field_lineage.py",
            "          python scripts/validate_volume_v2_warrant_lineage_history_audit.py --phase runtime\n"
            "          python scripts/validate_daily_canonical_field_lineage.py",
            "exactly one",
        ),
        (
            "Build volume v2 lineage audit from published snapshots",
            "          python scripts/build_volume_v2_warrant_lineage_history_audit.py --phase runtime\n"
            "          python scripts/validate_volume_v2_warrant_lineage_history_audit.py --phase runtime",
            "          python scripts/validate_volume_v2_warrant_lineage_history_audit.py --phase runtime\n"
            "          python scripts/build_volume_v2_warrant_lineage_history_audit.py --phase runtime",
            "in order",
        ),
        (
            "Build volume v2 lineage audit from published snapshots",
            "      - name: Build volume v2 lineage audit from published snapshots",
            "      - name: Build volume v2 lineage audit from published snapshots\n        if: false",
            "unconditional",
        ),
        (
            "Publish and validate volume v2 audit-source snapshots",
            "      - name: Publish and validate volume v2 audit-source snapshots",
            "      - name: Publish and validate volume v2 audit-source snapshots\n        if: false",
            "unconditional",
        ),
        (
            "Validate immutable published snapshot revisions",
            "      - name: Validate immutable published snapshot revisions",
            "      - name: Validate immutable published snapshot revisions\n        continue-on-error: true",
            "continue-on-error",
        ),
        (
            "Build volume v2 lineage audit from published snapshots",
            "      - name: Build volume v2 lineage audit from published snapshots",
            "      - name: Build volume v2 lineage audit from published snapshots\n        shell: bash {0}",
            "shell",
        ),
    ),
)
def test_runtime_current_snapshot_and_volume_contract_rejects_regressions(
    step_name: str,
    old: str,
    new: str,
    expected_error: str,
) -> None:
    text = boundaries.read_text(boundaries.DAILY_WORKFLOW)
    text = replace_workflow_step_literal(text, step_name, old, new)

    errors = boundaries.validate_daily_runtime_current_snapshot_and_volume_contract(
        text
    )

    assert any(expected_error in error for error in errors)


def test_runtime_current_contract_rejects_job_default_shell_override() -> None:
    text = boundaries.read_text(boundaries.DAILY_WORKFLOW).replace(
        "  daily-full-pipeline:\n",
        "  daily-full-pipeline:\n    defaults:\n      run:\n        shell: bash {0}\n",
        1,
    )

    errors = boundaries.validate_daily_runtime_current_snapshot_and_volume_contract(text)

    assert any("defaults.run.shell" in error for error in errors)


def test_daily_full_omits_retired_diagnostics_and_keeps_runtime_neighbors() -> None:
    text = boundaries.read_text(boundaries.DAILY_WORKFLOW)
    daily_job = boundaries.workflow_job_block(text, "daily-full-pipeline")

    assert boundaries.RETIRED_DAILY_HISTORICAL_DIAGNOSTIC_COMMANDS == (
        "python scripts/validate_daily_candidate_regression_cases.py",
        "python scripts/build_monthly_revenue_coverage_backfill_audit.py",
        "python scripts/validate_monthly_revenue_coverage_backfill_audit.py",
    )
    for command in boundaries.RETIRED_DAILY_HISTORICAL_DIAGNOSTIC_COMMANDS:
        assert daily_job.count(command) == 0
    for required_step in (
        "Build monthly revenue history",
        "Run daily stock monitor",
        "Validate catalyst layer",
    ):
        assert daily_job.count(f"- name: {required_step}") == 1


def test_daily_full_omits_repo_current_legacy_removal_guards() -> None:
    text = boundaries.read_text(boundaries.DAILY_WORKFLOW)

    assert boundaries.validate_daily_full_legacy_removal_guard(text) == []


@pytest.mark.parametrize("command", boundaries.LEGACY_REMOVAL_GUARD_COMMANDS)
@pytest.mark.parametrize("carrier_kind", ("canonical", "dot_slash", "continuation"))
def test_daily_full_rejects_active_legacy_removal_guard_reinsertion(
    command: str,
    carrier_kind: str,
) -> None:
    text = boundaries.read_text(boundaries.DAILY_WORKFLOW)
    marker = "      - name: Build remaining daily model artifacts\n        run: |\n"
    assert marker in text
    if carrier_kind == "canonical":
        carrier = command
    elif carrier_kind == "dot_slash":
        carrier = command.replace(" scripts/", " ./scripts/", 1)
    else:
        carrier = command.replace("python scripts/", "python \\\n            ./scripts/", 1)
    mutated = text.replace(marker, marker + f"          {carrier}\n", 1)

    errors = boundaries.validate_daily_full_legacy_removal_guard(mutated)

    assert any(command in error for error in errors)


def test_daily_full_legacy_removal_guard_ignores_comment_decoys() -> None:
    text = boundaries.read_text(boundaries.DAILY_WORKFLOW)
    marker = "      - name: Build remaining daily model artifacts\n        run: |\n"
    decoys = "".join(
        f"          # {command}\n"
        for command in boundaries.LEGACY_REMOVAL_GUARD_COMMANDS
    )

    mutated = text.replace(marker, marker + decoys, 1)

    assert boundaries.validate_daily_full_legacy_removal_guard(mutated) == []


def test_daily_full_early_validation_is_runtime_only() -> None:
    workflow = boundaries.read_text(boundaries.DAILY_WORKFLOW)
    install_start = workflow.index("      - name: Install dependencies")
    boundary_start = workflow.index("      - name: Validate daily production boundaries")
    boundary_end = workflow.index("\n      - name:", boundary_start + 1)
    boundary_step = workflow[boundary_start:boundary_end].rstrip()
    assert boundary_step == (
        "      - name: Validate daily production boundaries\n"
        "        run: |\n"
        "          python scripts/validate_daily_production_boundaries.py --runtime-critical-only"
    )

    consumer_runtime = "python scripts/validate_daily_pdf_contract_consumers.py --phase runtime"
    completion_runtime = "python scripts/validate_daily_pdf_completion_hard_gate.py --phase runtime"
    inventory_runtime = "python scripts/validate_pdf_production_inventory.py --phase runtime"
    commands = [line.strip() for line in workflow.splitlines()]
    assert "- name: Validate PDF prebuild contract" not in workflow
    assert commands.count("python scripts/validate_pdf_production_inventory.py --phase prebuild") == 0
    assert commands.count("python scripts/validate_pdf_production_inventory.py") == 0
    assert commands.count(consumer_runtime) == 1
    assert commands.count(completion_runtime) == 1
    assert commands.count(inventory_runtime) == 2
    assert commands.count("python scripts/validate_daily_pdf_contract_consumers.py") == 0
    assert commands.count("python scripts/validate_daily_pdf_completion_hard_gate.py") == 0
    assert install_start < boundary_start
    assert workflow.index("- name: Validate refreshed external-source integrity") > boundary_end
    assert "python scripts/validate_repo_advanced_integrity.py" in workflow
    assert "python scripts/validate_daily_pdf_role_manifest_contract.py" not in workflow


@pytest.mark.parametrize(
    ("runtime_command", "replacement"),
    (
        (
            "python scripts/validate_daily_pdf_contract_consumers.py --phase runtime",
            "python scripts/validate_daily_pdf_contract_consumers.py",
        ),
        (
            "python scripts/validate_daily_pdf_completion_hard_gate.py --phase runtime",
            "",
        ),
    ),
)
def test_runtime_critical_mode_rejects_missing_or_full_consumer_completion_gate(
    runtime_command: str,
    replacement: str,
) -> None:
    text = boundaries.read_text(boundaries.DAILY_WORKFLOW)
    mutated = text.replace(runtime_command, replacement, 1)

    errors = boundaries.validate_daily_runtime_critical_contracts(mutated)

    assert any("PDF" in error for error in errors)


def test_runtime_critical_mode_rejects_static_or_reordered_post_alias_command() -> None:
    text = boundaries.read_text(boundaries.DAILY_WORKFLOW)
    consumer = "python scripts/validate_daily_pdf_contract_consumers.py --phase runtime"
    completion = "python scripts/validate_daily_pdf_completion_hard_gate.py --phase runtime"
    mutated = text.replace(
        f"          {consumer}\n          {completion}",
        f"          {completion}\n          {consumer}\n"
        "          python scripts/validate_daily_pdf_shared_path_isolation.py",
        1,
    )

    errors = boundaries.validate_daily_runtime_critical_contracts(mutated)

    assert any("contain only the exact consumer" in error for error in errors)


@pytest.mark.parametrize(
    "replacement",
    (
        "",
        "python scripts/validate_pdf_production_inventory.py",
        "python scripts/validate_pdf_production_inventory.py --phase prebuild",
        "python scripts/validate_pdf_production_inventory.py --phase runtime || true",
    ),
)
def test_runtime_critical_mode_rejects_missing_or_mixed_pdf_inventory_gate(
    replacement: str,
) -> None:
    text = boundaries.read_text(boundaries.DAILY_WORKFLOW)
    runtime_command = "python scripts/validate_pdf_production_inventory.py --phase runtime"
    mutated = text.replace(runtime_command, replacement, 1)

    errors = boundaries.validate_daily_runtime_critical_contracts(mutated)

    assert any("PDF inventory" in error for error in errors)


def test_runtime_critical_mode_rejects_duplicate_pdf_inventory_gate() -> None:
    text = boundaries.read_text(boundaries.DAILY_WORKFLOW)
    runtime_command = "python scripts/validate_pdf_production_inventory.py --phase runtime"
    mutated = text.replace(runtime_command, f"{runtime_command}\n          {runtime_command}", 1)

    errors = boundaries.validate_daily_runtime_critical_contracts(mutated)

    assert any("exactly two" in error for error in errors)


@pytest.mark.parametrize(
    "mutation",
    (
        "if: false",
        "continue-on-error: true",
        "continue-on-error: ${{ github.event_name == 'workflow_dispatch' }}",
    ),
)
@pytest.mark.parametrize(
    "step_name",
    (
        "Validate official daily PDF contract",
        "Publish readme and multi-entry URL check",
    ),
)
def test_runtime_critical_mode_rejects_conditional_or_masked_pdf_inventory_step(
    step_name: str,
    mutation: str,
) -> None:
    text = boundaries.read_text(boundaries.DAILY_WORKFLOW)
    marker = f"      - name: {step_name}\n"
    mutated = text.replace(marker, f"{marker}        {mutation}\n", 1)

    errors = boundaries.validate_daily_runtime_critical_contracts(mutated)

    assert any("PDF runtime inventory step" in error for error in errors)


@pytest.mark.parametrize(
    "step_name",
    (
        "Validate official daily PDF contract",
        "Publish readme and multi-entry URL check",
    ),
)
def test_runtime_critical_mode_rejects_non_terminal_pdf_inventory_command(
    step_name: str,
) -> None:
    text = boundaries.read_text(boundaries.DAILY_WORKFLOW)
    block = boundaries.workflow_step_block(text, step_name)
    runtime_command = "python scripts/validate_pdf_production_inventory.py --phase runtime"
    mutated_block = block.replace(
        runtime_command,
        f"{runtime_command}\n          echo masked",
        1,
    )
    mutated = text.replace(block, mutated_block, 1)

    errors = boundaries.validate_daily_runtime_critical_contracts(mutated)

    assert any("final executable line" in error for error in errors)


def test_runtime_critical_mode_rejects_moved_pdf_inventory_command() -> None:
    text = boundaries.read_text(boundaries.DAILY_WORKFLOW)
    runtime_command = "python scripts/validate_pdf_production_inventory.py --phase runtime"
    official_block = boundaries.workflow_step_block(text, "Validate official daily PDF contract")
    mutated_official = official_block.replace(f"\n          {runtime_command}", "", 1)
    build_marker = "      - name: Build daily market report artifacts\n"
    mutated = text.replace(official_block, mutated_official, 1).replace(
        build_marker,
        "      - name: Premature PDF runtime inventory\n"
        "        run: |\n"
        f"          {runtime_command}\n\n"
        f"{build_marker}",
        1,
    )

    errors = boundaries.validate_daily_runtime_critical_contracts(mutated)

    assert any("post-alias PDF runtime step" in error for error in errors)


def test_runtime_critical_mode_rejects_post_alias_gate_after_artifact_commit() -> None:
    text = boundaries.read_text(boundaries.DAILY_WORKFLOW)
    official_block = boundaries.workflow_step_block(text, "Validate official daily PDF contract")
    artifact_block = boundaries.workflow_step_block(
        text,
        "Commit report artifacts, packets, and rules first",
    )
    mutated = text.replace(official_block + "\n", "", 1).replace(
        artifact_block,
        artifact_block + "\n" + official_block,
        1,
    )

    errors = boundaries.validate_daily_runtime_critical_contracts(mutated)

    assert any("before the artifact commit" in error for error in errors)


def test_runtime_critical_mode_does_not_call_repo_static_validators(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def unexpected_static_validation() -> list[str]:
        raise AssertionError("runtime-critical mode called a repo-static validator")

    for name in (
        "run_code_isolation_policy_validation",
        "run_repo_production_inventory_validation",
        "run_repo_file_lifecycle_inventory_validation",
        "run_repo_semantic_integrity_validation",
        "run_repo_advanced_integrity_validation",
    ):
        monkeypatch.setattr(boundaries, name, unexpected_static_validation)

    assert boundaries.main(["--runtime-critical-only"]) == 0


@pytest.mark.parametrize(
    "target_name",
    (
        "run_code_isolation_policy_validation",
        "run_repo_production_inventory_validation",
        "run_repo_file_lifecycle_inventory_validation",
        "run_repo_semantic_integrity_validation",
        "run_repo_advanced_integrity_validation",
    ),
)
def test_runtime_critical_mode_preserves_no_arg_static_validator_calls(
    monkeypatch: pytest.MonkeyPatch,
    target_name: str,
) -> None:
    for name in (
        "run_code_isolation_policy_validation",
        "run_repo_production_inventory_validation",
        "run_repo_file_lifecycle_inventory_validation",
        "run_repo_semantic_integrity_validation",
        "run_repo_advanced_integrity_validation",
    ):
        monkeypatch.setattr(
            boundaries,
            name,
            lambda: [],
        )
    monkeypatch.setattr(
        boundaries,
        target_name,
        lambda: (_ for _ in ()).throw(RuntimeError(target_name)),
    )

    with pytest.raises(RuntimeError, match=target_name):
        boundaries.main()


@pytest.mark.parametrize(
    ("old", "new"),
    (
        (
            "OFFICIAL_PRICE_TARGET_DATE: ${{ needs.market-session-preflight.outputs.expected_main_price_date }}",
            "OFFICIAL_PRICE_TARGET_DATE: 20260820",
        ),
        (
            "Publish final immutable freshness snapshot revision",
            "Publish premature immutable freshness snapshot revision",
        ),
        (
            "Materialize immutable recovery source bundle for production",
            "Skip immutable recovery source bundle for production",
        ),
        (
            '["git", "diff", "--name-only", "--no-renames", "-z", sys.argv[1], sys.argv[2], "--"]',
            '["git", "diff", "--name-only", "-z", sys.argv[1], sys.argv[2], "--"]',
        ),
    ),
)
def test_runtime_critical_mode_rejects_core_contract_mutations(
    old: str,
    new: str,
) -> None:
    text = boundaries.read_text(boundaries.DAILY_WORKFLOW)
    assert old in text
    mutated = text.replace(old, new, 1)
    assert boundaries.validate_daily_runtime_critical_contracts(mutated)


@pytest.mark.parametrize("step_name", ["Fetch latest official daily price", "Repair missing daily price source files"])
@pytest.mark.parametrize("replacement", ["          OFFICIAL_PRICE_TARGET_DATE: 20260820", "          UNRELATED_DATE: ${{ needs.market-session-preflight.outputs.expected_main_price_date }}"])
def test_runtime_critical_price_target_is_bound_to_each_step(step_name, replacement):
    text = boundaries.read_text(boundaries.DAILY_WORKFLOW)
    original = "          OFFICIAL_PRICE_TARGET_DATE: ${{ needs.market-session-preflight.outputs.expected_main_price_date }}"
    mutated = replace_workflow_step_literal(text, step_name, original, replacement)
    assert original in mutated  # The other correct step cannot mask this one.
    errors = boundaries.validate_daily_runtime_critical_contracts(mutated)
    assert any(step_name in error and "exact preflight date" in error for error in errors)


def test_full_mode_uses_same_price_target_step_contract(monkeypatch):
    def observed_contract(_text):
        raise RuntimeError("step-bound price target contract")
    monkeypatch.setattr(boundaries, "validate_daily_price_target_step_contract", observed_contract)
    with pytest.raises(RuntimeError, match="step-bound price target contract"):
        boundaries.main()


def test_runtime_critical_mode_rejects_unknown_argument() -> None:
    with pytest.raises(SystemExit) as exc_info:
        boundaries.main(["--not-a-real-mode"])
    assert exc_info.value.code == 2


def test_daily_operation_packet_uses_row_metric_contract_without_baseline_fallback() -> None:
    assert boundaries.validate_daily_operation_packet_row_metric_contract() == []


def test_research_production_boundary_validator_passes_current_repo() -> None:
    assert validate_research_production_boundaries.main() == 0


def test_apps_script_workflow_trigger_validator_passes_current_repo() -> None:
    assert validate_apps_script_workflow_triggers.main() == 0


@pytest.fixture
def apps_script_research_workflows(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    validator = validate_apps_script_workflow_triggers
    registry = validator.load_research_dispatch_registry()
    workflow_dir = tmp_path / "workflows"
    workflow_dir.mkdir()
    for workflow_path in validator.RESEARCH_WORKFLOW_PATHS:
        blocks = ["name: Research fixture\n\non:\n  workflow_dispatch:\n    inputs:\n"]
        for name, row in registry.items():
            if row["workflow_path"] == workflow_path:
                input_type = "boolean" if row["activation_mode"] == "workflow_only" else "string"
                blocks.append(
                    f"      {name}:\n        required: false\n"
                    f"        default: false\n        type: {input_type}\n"
                )
        blocks.append("\njobs: {}\n")
        (workflow_dir / Path(workflow_path).name).write_text("".join(blocks), encoding="utf-8")
    monkeypatch.setattr(validator, "WORKFLOW_DIR", workflow_dir)
    return registry


def test_apps_script_research_dispatch_registry_is_forward_compatible(
    apps_script_research_workflows,
) -> None:
    validator = validate_apps_script_workflow_triggers
    registry = apps_script_research_workflows
    staged_input = "run_revenue_unreacted_range_source_snapshot_projection_chain_only"
    workflow_only_input = "run_revenue_unreacted_range_forward_holdout_only"
    workflow_inputs = validator.workflow_inputs("research_backtest_pipeline.yml") | {
        staged_input
    }
    apps_inputs, guarded_inputs = validator.apps_script_research_dispatch_inputs()

    assert registry[staged_input]["activation_mode"] == "when_declared"
    assert registry[workflow_only_input]["activation_mode"] == "workflow_only"
    assert staged_input in workflow_inputs
    assert workflow_only_input in workflow_inputs
    assert staged_input in apps_inputs
    assert workflow_only_input not in apps_inputs
    assert workflow_only_input not in guarded_inputs
    assert guarded_inputs == {staged_input}

    errors: list[str] = []
    validator.validate_research_dispatch_contract(
        errors,
        workflow_input_names=workflow_inputs,
        workflow_input_defaults={
            name: validator.workflow_dispatch_input_property(
                "research_backtest_pipeline.yml", name, "default"
            )
            for name in workflow_inputs
        },
        workflow_input_types={
            name: validator.workflow_dispatch_input_property(
                "research_backtest_pipeline.yml", name, "type"
            )
            for name in workflow_inputs
        },
        apps_inputs=set(apps_inputs),
        guarded_inputs=guarded_inputs,
        registry=registry,
    )
    assert errors == []

    undeclared_errors: list[str] = []
    validator.validate_research_dispatch_contract(
        undeclared_errors,
        workflow_input_names=workflow_inputs - {staged_input},
        workflow_input_defaults={
            name: validator.workflow_dispatch_input_property(
                "research_backtest_pipeline.yml", name, "default"
            )
            for name in workflow_inputs - {staged_input}
        },
        workflow_input_types={
            name: validator.workflow_dispatch_input_property(
                "research_backtest_pipeline.yml", name, "type"
            )
            for name in workflow_inputs - {staged_input}
        },
        apps_inputs=set(apps_inputs),
        guarded_inputs=guarded_inputs,
        registry=registry,
    )
    assert undeclared_errors == []

    unknown_errors: list[str] = []
    validator.validate_research_dispatch_contract(
        unknown_errors,
        workflow_input_names={*workflow_inputs, "run_unregistered_research"},
        workflow_input_defaults={
            name: validator.workflow_dispatch_input_property(
                "research_backtest_pipeline.yml", name, "default"
            )
            for name in workflow_inputs
        },
        workflow_input_types={
            name: validator.workflow_dispatch_input_property(
                "research_backtest_pipeline.yml", name, "type"
            )
            for name in workflow_inputs
        },
        apps_inputs=set(apps_inputs),
        guarded_inputs=guarded_inputs,
        registry=registry,
    )
    assert any("unregistered Apps Script inputs" in error for error in unknown_errors)

    helper_body = validator.apps_script_function_body("researchBacktestInputs_")
    schema_body = validator.apps_script_function_body("workflowDispatchInputNames_")
    assert "if (!declaredInputs[inputName])" in helper_body
    assert "if (declaredInputs[inputName])" in helper_body
    assert 'githubJson_(\n    "get"' in schema_body
    assert 'payload.encoding !== "base64"' in schema_body


def test_four_model_research_inputs_are_workflow_only_and_forbidden_from_apps_script() -> None:
    validator = validate_apps_script_workflow_triggers
    registry = validator.load_research_dispatch_registry()
    workflow_inputs = validator.workflow_inputs("research_backtest_pipeline.yml")
    apps_inputs, guarded_inputs = validator.apps_script_research_dispatch_inputs()
    apps_script_text = validator.APPS_SCRIPT.read_text(encoding="utf-8")
    expected = {
        "run_hot_theme_pullback_research": (
            "hot_theme_pullback",
            "scripts/build_hot_theme_pullback_research.py",
        ),
        "run_pullback_short_reclaim_research": (
            "pullback_short_reclaim",
            "scripts/build_pullback_short_reclaim_research.py",
        ),
        "run_tdcc_stealth_accumulation_research": (
            "tdcc_stealth_accumulation",
            "scripts/build_tdcc_stealth_accumulation_research.py",
        ),
        "run_tdcc_short_term_continuation_d5_d10_research": (
            "tdcc_short_term_continuation_d5_d10",
            "scripts/build_tdcc_short_term_continuation_d5_d10_research.py",
        ),
    }

    for workflow_input, (owner, producer) in expected.items():
        row = registry[workflow_input]
        assert row == {
            "workflow_path": ".github/workflows/research_backtest_pipeline.yml",
            "workflow_input": workflow_input,
            "dispatch_value": "true",
            "activation_mode": "workflow_only",
            "owner": owner,
            "producer": producer,
            "notes": (
                "workflow-only model research input; "
                "forbidden from Apps Script dispatch"
            ),
        }
        assert workflow_input in workflow_inputs
        assert (
            validator.workflow_dispatch_input_property(
                "research_backtest_pipeline.yml", workflow_input, "default"
            )
            == "false"
        )
        assert (
            validator.workflow_dispatch_input_property(
                "research_backtest_pipeline.yml", workflow_input, "type"
            )
            == "boolean"
        )
        assert workflow_input not in apps_inputs
        assert workflow_input not in guarded_inputs
        assert workflow_input not in apps_script_text


def test_apps_script_research_dispatch_workflow_only_contract_is_fail_closed() -> None:
    validator = validate_apps_script_workflow_triggers
    workflow_only_input = "run_revenue_unreacted_range_forward_holdout_only"
    registry = {
        workflow_only_input: {
            "workflow_path": validator.RESEARCH_WORKFLOW_PATH,
            "activation_mode": "workflow_only",
        },
    }
    valid_kwargs = {
        "workflow_input_names": {workflow_only_input},
        "workflow_input_defaults": {workflow_only_input: "false"},
        "workflow_input_types": {workflow_only_input: "boolean"},
        "apps_inputs": set(),
        "guarded_inputs": set(),
        "registry": registry,
    }

    errors: list[str] = []
    validator.validate_research_dispatch_contract(errors, **valid_kwargs)
    assert errors == []

    missing_errors: list[str] = []
    validator.validate_research_dispatch_contract(
        missing_errors,
        **{**valid_kwargs, "workflow_input_names": set()},
    )
    assert any("missing workflow-only inputs" in error for error in missing_errors)

    default_errors: list[str] = []
    validator.validate_research_dispatch_contract(
        default_errors,
        **{
            **valid_kwargs,
            "workflow_input_defaults": {
                **valid_kwargs["workflow_input_defaults"],
                workflow_only_input: "true",
            },
        },
    )
    assert any("must default false" in error for error in default_errors)

    type_errors: list[str] = []
    validator.validate_research_dispatch_contract(
        type_errors,
        **{
            **valid_kwargs,
            "workflow_input_types": {
                **valid_kwargs["workflow_input_types"],
                workflow_only_input: "string",
            },
        },
    )
    assert any("must use type boolean" in error for error in type_errors)

    apps_errors: list[str] = []
    validator.validate_research_dispatch_contract(
        apps_errors,
        **{
            **valid_kwargs,
            "apps_inputs": {workflow_only_input},
            "guarded_inputs": {workflow_only_input},
        },
    )
    assert any("must not appear in Apps Script" in error for error in apps_errors)
    assert any("must not be guarded by Apps Script" in error for error in apps_errors)

    unknown_mode_errors: list[str] = []
    validator.validate_research_dispatch_contract(
        unknown_mode_errors,
        **{
            **valid_kwargs,
            "registry": {
                workflow_only_input: {
                    "workflow_path": validator.RESEARCH_WORKFLOW_PATH,
                    "activation_mode": "unknown",
                },
            },
        },
    )
    assert any("unknown activation modes" in error for error in unknown_mode_errors)


@pytest.mark.parametrize(
    ("input_name", "wrong_path"),
    [
        ("run_tdcc_stealth_accumulation_price_pit_audit", ".github/workflows/research_backtest_pipeline.yml"),
        ("run_market_timing", ".github/workflows/tdcc_stealth_accumulation_price_pit_audit.yml"),
        ("run_tdcc_stealth_accumulation_price_pit_audit", ".github/workflows/unregistered.yml"),
        ("run_market_timing", ".github/workflows/unregistered.yml"),
        ("run_tdcc_stealth_accumulation_price_pit_audit", ".github/workflows/../workflows/tdcc_stealth_accumulation_price_pit_audit.yml"),
        ("run_tdcc_stealth_accumulation_corporate_action_ledger", ".github/workflows/research_backtest_pipeline.yml"),
        ("run_tdcc_stealth_accumulation_corporate_action_ledger", ".github/workflows/tdcc_stealth_accumulation_operation_replay.yml"),
        ("run_tdcc_stealth_accumulation_corporate_action_ledger", ".github/workflows/../workflows/tdcc_stealth_accumulation_corporate_action_ledger.yml"),
        ("run_market_timing", ".github/workflows/tdcc_stealth_accumulation_corporate_action_ledger.yml"),
    ],
)
def test_apps_script_research_dispatch_registry_rejects_wrong_paths(
    tmp_path: Path, apps_script_research_workflows, input_name: str, wrong_path: str,
) -> None:
    validator = validate_apps_script_workflow_triggers
    registry = apps_script_research_workflows
    registry[input_name]["workflow_path"] = wrong_path
    path = tmp_path / "registry.csv"
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(next(iter(registry.values()))))
        writer.writeheader()
        writer.writerows(registry.values())
    with pytest.raises(ValueError, match="wrong workflow"):
        validator.load_research_dispatch_registry(path)


@pytest.mark.parametrize("activation_mode", ["required", "when_declared"])
@pytest.mark.parametrize("input_name", [
    "run_tdcc_stealth_accumulation_price_pit_audit",
    "run_tdcc_stealth_accumulation_corporate_action_ledger",
])
def test_apps_script_research_dispatch_audit_cannot_be_gas_eligible(
    tmp_path: Path, apps_script_research_workflows, activation_mode: str, input_name: str,
) -> None:
    validator = validate_apps_script_workflow_triggers
    registry = apps_script_research_workflows
    registry[input_name]["activation_mode"] = activation_mode
    path = tmp_path / "registry.csv"
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(next(iter(registry.values()))))
        writer.writeheader()
        writer.writerows(registry.values())
    with pytest.raises(ValueError, match="must remain workflow_only"):
        validator.load_research_dispatch_registry(path)


def test_apps_script_research_dispatch_two_workflow_scopes(apps_script_research_workflows) -> None:
    validator = validate_apps_script_workflow_triggers
    registry = apps_script_research_workflows
    audit_input = "run_tdcc_stealth_accumulation_price_pit_audit"
    audit_path = ".github/workflows/tdcc_stealth_accumulation_price_pit_audit.yml"
    assert registry[audit_input]["workflow_path"] == audit_path
    assert registry[audit_input]["activation_mode"] == "workflow_only"
    apps_inputs, guarded = validator.apps_script_research_dispatch_inputs()
    errors: list[str] = []
    observed = validator.validate_research_workflow_registries(
        errors, registry=registry, apps_inputs=set(apps_inputs), guarded_inputs=guarded,
    )
    assert errors == []
    assert set(observed) == {validator.RESEARCH_WORKFLOW_PATH, audit_path, validator.TDCC_OPERATION_REPLAY_WORKFLOW_PATH, validator.TDCC_RECEIPTED_REPLAY_WORKFLOW_PATH, validator.TDCC_CORPORATE_ACTION_LEDGER_WORKFLOW_PATH}
    assert observed[validator.TDCC_OPERATION_REPLAY_WORKFLOW_PATH] == {validator.TDCC_OPERATION_REPLAY_INPUT}
    assert registry[validator.TDCC_OPERATION_REPLAY_INPUT]["activation_mode"] == "workflow_only"
    assert observed[validator.TDCC_RECEIPTED_REPLAY_WORKFLOW_PATH] == {validator.TDCC_RECEIPTED_REPLAY_INPUT}
    assert registry[validator.TDCC_RECEIPTED_REPLAY_INPUT]["activation_mode"] == "workflow_only"
    assert validator.TDCC_RECEIPTED_REPLAY_INPUT not in apps_inputs | dict.fromkeys(guarded)
    assert observed[validator.TDCC_CORPORATE_ACTION_LEDGER_WORKFLOW_PATH] == {validator.TDCC_CORPORATE_ACTION_LEDGER_INPUT}
    assert registry[validator.TDCC_CORPORATE_ACTION_LEDGER_INPUT]["activation_mode"] == "workflow_only"
    assert validator.TDCC_CORPORATE_ACTION_LEDGER_INPUT not in apps_inputs | dict.fromkeys(guarded)
    assert len(observed[validator.RESEARCH_WORKFLOW_PATH]) == 25
    assert observed[audit_path] == {audit_input}
    assert audit_input not in observed[validator.RESEARCH_WORKFLOW_PATH]
    assert audit_input not in apps_inputs | dict.fromkeys(guarded)


@pytest.mark.parametrize(
    ("workflow_path", "input_name"),
    [
        (".github/workflows/research_backtest_pipeline.yml", "run_hot_theme_pullback_research"),
        (".github/workflows/tdcc_stealth_accumulation_price_pit_audit.yml", "run_tdcc_stealth_accumulation_price_pit_audit"),
        (".github/workflows/tdcc_stealth_accumulation_operation_replay.yml", "run_tdcc_stealth_accumulation_operation_replay"),
        (".github/workflows/tdcc_stealth_accumulation_receipted_marketwide_replay.yml", "run_tdcc_stealth_accumulation_receipted_marketwide_replay"),
        (".github/workflows/tdcc_stealth_accumulation_corporate_action_ledger.yml", "run_tdcc_stealth_accumulation_corporate_action_ledger"),
    ],
)
@pytest.mark.parametrize(
    ("mutation", "expected_error"),
    [
        ("missing", "missing workflow-only inputs"),
        ("default", "must default false"),
        ("type", "must use type boolean"),
        ("declared", "must not appear in Apps Script"),
        ("guarded", "must not be guarded by Apps Script"),
    ],
)
def test_apps_script_research_dispatch_scoped_workflow_only_negative_cases(
    apps_script_research_workflows, workflow_path: str, input_name: str,
    mutation: str, expected_error: str,
) -> None:
    validator = validate_apps_script_workflow_triggers
    path = validator.WORKFLOW_DIR / Path(workflow_path).name
    block = (
        f"      {input_name}:\n        required: false\n"
        "        default: false\n        type: boolean\n"
    )
    text = path.read_text(encoding="utf-8")
    assert block in text
    apps_inputs, guarded = validator.apps_script_research_dispatch_inputs()
    if mutation == "missing":
        text = text.replace(block, "")
    elif mutation == "default":
        text = text.replace(block, block.replace("default: false", "default: true"))
    elif mutation == "type":
        text = text.replace(block, block.replace("type: boolean", "type: string"))
    elif mutation == "declared":
        apps_inputs[input_name] = "true"
    elif mutation == "guarded":
        guarded.add(input_name)
    path.write_text(text, encoding="utf-8")
    errors: list[str] = []
    validator.validate_research_workflow_registries(
        errors, registry=apps_script_research_workflows,
        apps_inputs=set(apps_inputs), guarded_inputs=guarded,
    )
    assert any(workflow_path in error and expected_error in error for error in errors)


@pytest.mark.parametrize(("workflow_path", "input_name"), [
    (".github/workflows/tdcc_stealth_accumulation_price_pit_audit.yml", "run_tdcc_stealth_accumulation_price_pit_audit"),
    (".github/workflows/tdcc_stealth_accumulation_corporate_action_ledger.yml", "run_tdcc_stealth_accumulation_corporate_action_ledger"),
])
def test_apps_script_research_dispatch_new_workflow_rejects_other_scopes(
    apps_script_research_workflows, workflow_path: str, input_name: str,
) -> None:
    validator = validate_apps_script_workflow_triggers
    apps_inputs, guarded = validator.apps_script_research_dispatch_inputs()
    kwargs = {
        "workflow_path": workflow_path,
        "workflow_input_names": {input_name},
        "workflow_input_defaults": {input_name: "false"},
        "workflow_input_types": {input_name: "boolean"},
        "apps_inputs": set(apps_inputs), "guarded_inputs": guarded,
        "registry": apps_script_research_workflows,
    }
    errors: list[str] = []
    validator.validate_research_dispatch_contract(errors, **kwargs)
    assert errors == []
    for input_name in ("run_market_timing", "run_hot_theme_pullback_research", "run_unregistered"):
        errors = []
        validator.validate_research_dispatch_contract(
            errors, **{**kwargs, "workflow_input_names": {*kwargs["workflow_input_names"], input_name}},
        )
        assert any("unregistered Apps Script inputs" in error for error in errors)
    errors = []
    validator.validate_research_dispatch_contract(
        errors, **{**kwargs, "workflow_path": ".github/workflows/unregistered.yml"},
    )
    assert any("Unregistered research workflow path" in error for error in errors)


def test_apps_script_research_dispatch_required_and_guarded_checks_survive_split(
    apps_script_research_workflows,
) -> None:
    validator = validate_apps_script_workflow_triggers
    apps_inputs, guarded = validator.apps_script_research_dispatch_inputs()
    for changed_apps, changed_guarded, expected in (
        (set(apps_inputs) - {"run_market_timing"}, guarded, "source must exactly match"),
        (set(apps_inputs), set(), "must exactly match when_declared"),
        (set(apps_inputs) | {"run_unregistered"}, guarded, "unguarded unknown inputs"),
    ):
        errors: list[str] = []
        validator.validate_research_workflow_registries(
            errors, registry=apps_script_research_workflows,
            apps_inputs=changed_apps, guarded_inputs=changed_guarded,
        )
        assert any(expected in error for error in errors)
    path = validator.WORKFLOW_DIR / "research_backtest_pipeline.yml"
    text = path.read_text(encoding="utf-8")
    block = "      run_market_timing:\n        required: false\n        default: false\n        type: string\n"
    assert block in text
    path.write_text(text.replace(block, ""), encoding="utf-8")
    errors = []
    validator.validate_research_workflow_registries(
        errors, registry=apps_script_research_workflows,
        apps_inputs=set(apps_inputs), guarded_inputs=guarded,
    )
    assert any("missing required Apps Script inputs" in error for error in errors)


@pytest.mark.parametrize("workflow_path", [
    ".github/workflows/tdcc_stealth_accumulation_price_pit_audit.yml",
    ".github/workflows/tdcc_stealth_accumulation_corporate_action_ledger.yml",
])
def test_apps_script_research_dispatch_missing_new_workflow_fails_closed(
    apps_script_research_workflows, workflow_path: str,
) -> None:
    validator = validate_apps_script_workflow_triggers
    (validator.WORKFLOW_DIR / Path(workflow_path).name).unlink()
    apps_inputs, guarded = validator.apps_script_research_dispatch_inputs()
    errors: list[str] = []
    validator.validate_research_workflow_registries(
        errors, registry=apps_script_research_workflows,
        apps_inputs=set(apps_inputs), guarded_inputs=guarded,
    )
    assert len(errors) == 1
    assert "Research workflow unavailable" in errors[0]
    assert workflow_path in errors[0]


def test_apps_script_research_dispatch_main_validates_both_workflows(
    apps_script_research_workflows, monkeypatch: pytest.MonkeyPatch,
) -> None:
    validator = validate_apps_script_workflow_triggers
    actual_validate = validator.validate_research_dispatch_contract
    observed: list[str] = []

    class BothScopesReached(Exception):
        pass

    def record_scope(errors, **kwargs):
        actual_validate(errors, **kwargs)
        assert errors == []
        observed.append(kwargs["workflow_path"])
        if len(observed) == len(validator.RESEARCH_WORKFLOW_PATHS):
            # Stop before unrelated daily/TDCC validators need their own files.
            raise BothScopesReached

    monkeypatch.setattr(validator, "validate_research_dispatch_contract", record_scope)
    with pytest.raises(BothScopesReached):
        validator.main()
    assert observed == [
        ".github/workflows/research_backtest_pipeline.yml",
        ".github/workflows/tdcc_stealth_accumulation_price_pit_audit.yml",
        ".github/workflows/tdcc_stealth_accumulation_operation_replay.yml",
        ".github/workflows/tdcc_stealth_accumulation_receipted_marketwide_replay.yml",
        ".github/workflows/tdcc_stealth_accumulation_corporate_action_ledger.yml",
    ]


def test_tdcc_corporate_action_ledger_is_exact_manual_workflow_only_registration() -> None:
    validator = validate_apps_script_workflow_triggers
    input_name = "run_tdcc_stealth_accumulation_corporate_action_ledger"
    workflow_path = ".github/workflows/tdcc_stealth_accumulation_corporate_action_ledger.yml"
    workflow_name = Path(workflow_path).name
    registry = validator.load_research_dispatch_registry()
    assert registry[input_name] == {
        "workflow_path": workflow_path,
        "workflow_input": input_name,
        "dispatch_value": "true",
        "activation_mode": "workflow_only",
        "owner": "tdcc_stealth_accumulation_corporate_action_ledger",
        "producer": "scripts/build_tdcc_stealth_accumulation_corporate_action_ledger.py",
        "notes": "Manual-only corporate-action ledger v1; forbidden from Apps Script dispatch",
    }
    assert validator.research_input_workflow_path(input_name) == workflow_path
    assert validator.workflow_inputs(workflow_name) == {input_name}
    assert validator.workflow_dispatch_input_property(workflow_name, input_name, "type") == "boolean"
    assert validator.workflow_dispatch_input_property(workflow_name, input_name, "default") == "false"
    apps_inputs, guarded_inputs = validator.apps_script_research_dispatch_inputs()
    assert input_name not in apps_inputs and input_name not in guarded_inputs
    assert workflow_name not in validator.apps_script_dispatches()
    assert workflow_name not in validator.EXPECTED_DISPATCHES
    apps_text = validator.APPS_SCRIPT.read_text(encoding="utf-8")
    assert input_name not in apps_text and workflow_name not in apps_text
    text = (ROOT / workflow_path).read_text(encoding="utf-8")
    assert "\n  schedule:" not in text
    assert "\n  push:" not in text
    assert "\n  pull_request:" not in text
    no_op = text.split("  no-op:\n", 1)[1].split("  tdcc-stealth-accumulation-corporate-action-ledger:\n", 1)[0]
    assert no_op == (
        "    if: ${{ !(github.event.inputs.run_tdcc_stealth_accumulation_corporate_action_ledger == 'true') }}\n"
        "    runs-on: ubuntu-latest\n"
        "    permissions: {}\n"
        "    steps:\n"
        "      - name: No research selected\n"
        "        shell: bash\n"
        "        run: printf 'No research selected; no repository checkout or artifact writes.\\n'\n\n"
    )


@pytest.mark.parametrize("activation_mode", ["required", "when_declared"])
def test_tdcc_corporate_action_ledger_in_memory_registry_cannot_enable_gas(
    apps_script_research_workflows, activation_mode: str,
) -> None:
    validator = validate_apps_script_workflow_triggers
    registry = apps_script_research_workflows
    registry[validator.TDCC_CORPORATE_ACTION_LEDGER_INPUT]["activation_mode"] = activation_mode
    apps_inputs, guarded = validator.apps_script_research_dispatch_inputs()
    errors: list[str] = []
    validator.validate_research_workflow_registries(
        errors, registry=registry, apps_inputs=set(apps_inputs), guarded_inputs=guarded,
    )
    assert any("corporate-action ledger input must remain workflow_only" in error for error in errors)


def test_tdcc_corporate_action_ledger_direct_apps_script_dispatch_is_rejected(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    validator = validate_apps_script_workflow_triggers
    actual = validator.apps_script_dispatches()
    changed = {**actual, Path(validator.TDCC_CORPORATE_ACTION_LEDGER_WORKFLOW_PATH).name: {
        validator.TDCC_CORPORATE_ACTION_LEDGER_INPUT: "true",
    }}
    monkeypatch.setattr(validator, "apps_script_dispatches", lambda: changed)
    assert validator.main() == 1
    assert "Workflow-only TDCC corporate-action ledger must not be dispatched by Apps Script" in capsys.readouterr().out


def test_tdcc_corporate_action_ledger_registration_keeps_existing_apps_script_schedules() -> None:
    validator = validate_apps_script_workflow_triggers
    assert validator.EXPECTED_DISPATCHES == {
        "daily_full_pipeline.yml", "repair_recent_daily_price_gaps.yml",
        "repair_tdcc_monthly_history_gaps.yml", "individual_stock_data_refresh.yml",
        "tdcc_weekly.yml", "event_catalyst_update.yml", "weekly_theme_review.yml",
        "research_backtest_pipeline.yml",
        "stock_data_only.yml",
    }
    assert validator.SCHEDULED_WORKFLOW_DISPATCHES == [
        ("triggerEventCatalystUpdate morning", {0, 1, 2, 3, 4, 5, 6}, 8 * 60 + 10),
        ("triggerTdccHistoryGapRepair", {2}, 9 * 60 + 30),
        ("triggerTdccWeeklyReport", {6}, 15 * 60 + 30),
        ("triggerEventCatalystUpdate evening", {0, 1, 2, 3, 4, 5, 6}, 18 * 60 + 10),
        ("triggerDailyStockMonitor", {1, 2, 3, 4, 5}, 19 * 60 + 30),
        ("triggerEveningDataOnlyRepair", {1, 2, 3, 4, 5}, 20 * 60 + 30),
        ("triggerWeeklyThemeReview", {0}, 19 * 60 + 30),
        ("triggerResearchBacktestPipeline", {0}, 21 * 60 + 10),
        ("triggerIndividualStockDataRefresh", {0, 1, 2, 3, 4, 5, 6}, 22 * 60 + 20),
    ]


def test_apps_script_daily_trigger_skips_weekends_and_disables_raw_health_check() -> None:
    body = validate_apps_script_workflow_triggers.apps_script_function_body(
        "triggerDailyStockMonitor"
    )

    assert "dayOfWeek === 0 || dayOfWeek === 6" in body
    assert 'dispatchWorkflow_("daily_full_pipeline.yml", {' in body
    assert 'run_raw_health_check: "false"' in body


def test_apps_script_recent_daily_price_gap_repair_trigger_is_weekday_only() -> None:
    body = validate_apps_script_workflow_triggers.apps_script_function_body(
        "triggerDailyPriceGapRepair"
    )

    assert "dayOfWeek === 0 || dayOfWeek === 6" in body
    assert 'dispatchWorkflow_("repair_recent_daily_price_gaps.yml", {' in body
    assert 'lookback_days: "7"' in body
    assert 'max_repair_dates: "5"' in body


def test_apps_script_morning_handler_and_price_gap_install_remove_hashes_are_stable() -> None:
    fixture = (
        ROOT / "tests" / "fixtures" / "evening_data_only_early_gas_hashes.json"
    )
    expected_hashes = json.loads(fixture.read_text(encoding="utf-8"))
    actual_hashes = {}
    for function_name in expected_hashes:
        body = validate_apps_script_workflow_triggers.apps_script_function_body(function_name)
        if function_name in validate_apps_script_workflow_triggers.SCHEDULED_DATA_ONLY_FUNCTIONS:
            prefix = validate_apps_script_workflow_triggers.scheduled_data_only_guard(function_name)
            assert body.startswith(prefix)
            body = body[len(prefix):]
        # The original manual path stays frozen; scheduled-event behavior has
        # separate execution tests and must not revive the legacy repair chain.
        actual_hashes[function_name] = hashlib.sha256(body.encode("utf-8")).hexdigest()

    assert actual_hashes == expected_hashes


def test_apps_script_evening_data_only_trigger_is_weekday_deterministic() -> None:
    body = validate_apps_script_workflow_triggers.apps_script_function_body(
        "triggerEveningDataOnlyRepair"
    )

    assert "const dayOfWeek = currentWeekday_();" in body
    assert "new Date().getDay()" not in body


@pytest.mark.parametrize(
    ("function_name", "old", "new", "expected_error"),
    [
        (
            "installAllWorkflowTriggers",
            "installEveningDataOnlyRepairTrigger_();",
            "",
            "exactly once",
        ),
        (
            "installAllWorkflowTriggers",
            'removeTriggersForFunction_("triggerDailyPriceGapRepair");',
            "",
            "remove the retired 10:30 daily price-gap trigger exactly once",
        ),
        (
            "installAllWorkflowTriggers",
            'removeTriggersForFunction_("triggerDailyPriceGapRepair");',
            "installDailyPriceGapRepairTrigger_();",
            "must not reinstall the retired 10:30 daily price-gap trigger",
        ),
        (
            "installAllWorkflowTriggers",
            "installEveningDataOnlyRepairTrigger_();",
            "installEveningDataOnlyRepairTrigger_();\n  installEveningDataOnlyRepairTrigger_();",
            "exactly once",
        ),
        (
            "installEveningDataOnlyRepairTrigger_",
            'removeTriggersForFunction_("triggerEveningDataOnlyRepair");',
            "",
            "remove exactly the triggerEveningDataOnlyRepair handler",
        ),
        (
            "installEveningDataOnlyRepairTrigger_",
            'removeTriggersForFunction_("triggerEveningDataOnlyRepair");',
            'removeTriggersForFunction_("triggerDailyPriceGapRepair");',
            "remove exactly the triggerEveningDataOnlyRepair handler",
        ),
        (
            "installEveningDataOnlyRepairTrigger_",
            'ScriptApp.newTrigger("triggerEveningDataOnlyRepair")',
            'ScriptApp.newTrigger("triggerDailyPriceGapRepair")',
            "create exactly one triggerEveningDataOnlyRepair handler",
        ),
        (
            "installEveningDataOnlyRepairTrigger_",
            '.inTimezone("Asia/Taipei")',
            '.inTimezone("UTC")',
            'inTimezone("Asia/Taipei")',
        ),
        (
            "installEveningDataOnlyRepairTrigger_",
            ".atHour(20)",
            ".atHour(21)",
            "atHour(20)",
        ),
        (
            "installEveningDataOnlyRepairTrigger_",
            ".nearMinute(30)",
            ".nearMinute(31)",
            "nearMinute(30)",
        ),
        (
            "installEveningDataOnlyRepairTrigger_",
            ".everyDays(1)\n    .atHour(20)",
            ".atHour(20)\n    .everyDays(1)",
            "exact ordered daily 20:30 Asia/Taipei trigger builder chain",
        ),
    ],
    ids=[
        "missing-install-all-call",
        "duplicate-install-all-call",
        "missing-retired-morning-cleanup",
        "reinstall-retired-morning-trigger",
        "missing-cleanup",
        "wrong-cleanup-handler",
        "wrong-handler",
        "wrong-timezone",
        "wrong-hour",
        "wrong-minute",
        "wrong-builder-order",
    ],
)
def test_apps_script_evening_installer_contract_rejects_mutations(
    function_name: str,
    old: str,
    new: str,
    expected_error: str,
) -> None:
    source = (ROOT / "docs" / "apps_script_workflow_trigger.gs").read_text(
        encoding="utf-8"
    )
    mutated = replace_apps_script_function_literal(
        source,
        function_name,
        old,
        new,
    )
    errors: list[str] = []

    validate_apps_script_workflow_triggers.validate_evening_data_only_trigger_installation(
        errors,
        apps_script_text=mutated,
    )

    assert any(expected_error in error for error in errors), errors


def test_apps_script_evening_data_only_repair_retry_and_reconciliation_behavior(
    tmp_path: Path,
) -> None:
    node = resolve_test_node()

    source = (ROOT / "docs" / "apps_script_workflow_trigger.gs").read_text(
        encoding="utf-8"
    )
    harness = r'''
const TARGET_DATE = "20260721";
const WORKFLOW = "repair_recent_daily_price_gaps.yml";
const BASE_SHA = "a".repeat(40);
const ALT_SHA = "b".repeat(40);
const START_TIME = new Date("2026-07-21T20:30:00.000Z").getTime();

let scriptProperties = {};
let dispatches = [];
let workflowRuns = {};
let correlationRuns = [];
let marketSessionProvider = function () { return { assessment_date: TARGET_DATE, market_status: "open" }; };
let dispatchError = null;
let nowCursorMs = START_TIME;
let mainShaValue = BASE_SHA;
let preflightMode = "";
let formatDateWeekdayOverride = null;
let historyPropertyFailureMode = "";
let correlationApiFailureMode = "";
let harnessUuidCounter = 0;

function setNow(iso) {
  nowCursorMs = new Date(iso).getTime();
}

function setCorrelationRuns(values) {
  correlationRuns = values.slice();
}

function setWorkflowRuns(values) {
  workflowRuns = {};
  Object.keys(values).forEach(function (runId) {
    workflowRuns[runId] = values[runId];
  });
}

function setHistoryPropertyFailureMode(mode) {
  historyPropertyFailureMode = mode || "";
}

function setCorrelationApiFailureMode(mode) {
  correlationApiFailureMode = mode || "";
}

  function setState(state) {
    if (!state) {
      delete scriptProperties[EVENING_DATA_ONLY_STATE_PROPERTY];
      return;
    }
    scriptProperties[EVENING_DATA_ONLY_STATE_PROPERTY] = JSON.stringify(state);
  }

  function setStateWithEveningIdentity(state) {
    if (!state) {
      setState(null);
      return;
    }
    const clone = JSON.parse(JSON.stringify(state));
    const attemptedCorrelationId = clone.dispatch_correlation_id == null ? null : String(clone.dispatch_correlation_id);
    const correlationId = attemptedCorrelationId != null ? attemptedCorrelationId : buildHarnessCorrelationId(Number(clone.attempt_count || 1));
    clone.dispatch_correlation_id = correlationId;
    clone.expected_run_display_title = buildEveningDataOnlyRunDisplayTitle_(correlationId);
    setState(clone);
  }

function setHistory(stateRows) {
  if (!stateRows) {
    delete scriptProperties[EVENING_DATA_ONLY_DISPATCH_HISTORY_PROPERTY];
    return;
  }
  scriptProperties[EVENING_DATA_ONLY_DISPATCH_HISTORY_PROPERTY] = JSON.stringify(stateRows);
}

function resetHarness() {
    scriptProperties = {};
    scriptProperties[GITHUB_PAT_PROPERTY] = "local-dev-token";
    scriptProperties[GITHUB_TOKEN_FALLBACK_PROPERTY] = "local-dev-token";
  dispatches = [];
  workflowRuns = {};
  correlationRuns = [];
  dispatchError = null;
  nowCursorMs = START_TIME;
  mainShaValue = BASE_SHA;
  preflightMode = "";
  formatDateWeekdayOverride = null;
  historyPropertyFailureMode = "";
  correlationApiFailureMode = "";
  harnessUuidCounter = 0;
  currentDate_ = function () { return new Date("2026-07-21T12:00:00.000Z"); };
  taipeiYyyyMmDd_ = function () { return TARGET_DATE; };
  marketSessionProvider = function () { return { assessment_date: TARGET_DATE, market_status: "open" }; };
  delete scriptProperties[EVENING_DATA_ONLY_DISPATCH_HISTORY_PROPERTY];
}

global.Date.now = function () { return nowCursorMs; };

global.PropertiesService = {
  getScriptProperties: function () {
    return {
      getProperty: function (key) {
        if (key === EVENING_DATA_ONLY_DISPATCH_HISTORY_PROPERTY) {
          if (historyPropertyFailureMode === "get") {
            throw new Error("simulated history property get failure");
          }
          if (historyPropertyFailureMode === "parse") {
            return "{not-json";
          }
        }
        return scriptProperties[key] || null;
      },
      setProperty: function (key, value) {
        if (key === EVENING_DATA_ONLY_DISPATCH_HISTORY_PROPERTY && historyPropertyFailureMode === "set") {
          throw new Error("simulated history property set failure");
        }
        scriptProperties[key] = String(value);
      },
    };
  },
};

global.LockService = {
  getScriptLock: function () {
    return {
      waitLock: function () {},
      releaseLock: function () {},
    };
  },
};

function currentFormatDateWeekday_(dateObj) {
  if (formatDateWeekdayOverride != null) {
    return String(formatDateWeekdayOverride);
  }
  const date = dateObj ? new Date(dateObj) : currentDate_();
  const jsWeekday = date.getUTCDay();
  return String(jsWeekday === 0 ? 7 : jsWeekday);
}

function setCurrentWeekdayFormatDate_(value) {
  formatDateWeekdayOverride = value == null ? null : Number(value);
}

global.Utilities = {
  sleep: function () {},
  getUuid: function () {
    harnessUuidCounter += 1;
    return "u" + String(harnessUuidCounter);
  },
  formatDate: function (date, timezone, format) {
    if (format === "u") {
      return currentFormatDateWeekday_(date);
    }
    if (format === "yyyyMMdd") {
      return TARGET_DATE;
    }
    return new Date(date).toISOString();
  },
};
global.UrlFetchApp = {
  fetch: function () {
    return {
      getResponseCode: function () {
        return 204;
      },
      getContentText: function () {
        return "{}";
      },
    };
  },
};
global.Logger = { log: function () {} };

function buildHarnessCorrelationId(attemptCount) {
  const resolvedAttemptCount = Math.max(Number(attemptCount || 1), 1);
  return (
    "evening-" +
    TARGET_DATE +
    "-attempt-" +
    String(resolvedAttemptCount) +
    "-u" +
    String(resolvedAttemptCount)
  );
}

function buildHarnessDisplayTitle(attemptCount) {
  return buildEveningDataOnlyRunDisplayTitle_(buildHarnessCorrelationId(attemptCount));
}

function currentEveningDispatchAttemptFromState_() {
  if (!scriptProperties[EVENING_DATA_ONLY_STATE_PROPERTY]) {
    return 1;
  }
  try {
    const state = JSON.parse(scriptProperties[EVENING_DATA_ONLY_STATE_PROPERTY]);
    return Number(state.attempt_count || 1);
  } catch {
    return 1;
  }
}

function currentEveningExpectedDisplayTitleFromState_() {
  if (!scriptProperties[EVENING_DATA_ONLY_STATE_PROPERTY]) {
    return "";
  }
  try {
    const state = JSON.parse(scriptProperties[EVENING_DATA_ONLY_STATE_PROPERTY]);
    return String(state.expected_run_display_title || "");
  } catch {
    return "";
  }
}

function buildHarnessDefaultRunDisplayTitle_() {
  const stateRaw = scriptProperties[EVENING_DATA_ONLY_STATE_PROPERTY];
  if (!stateRaw) {
    return buildHarnessDisplayTitle(1);
  }
  try {
    const state = JSON.parse(stateRaw);
    const phase = String(state.phase || "");
    const attemptCount = Number(state.attempt_count || 1);
    if (phase === "run_completed_non_success") {
      return buildHarnessDisplayTitle(attemptCount + 1);
    }
    return String(state.expected_run_display_title || buildHarnessDisplayTitle(attemptCount));
  } catch {
    return buildHarnessDisplayTitle(1);
  }
}

currentDate_ = function () { return new Date("2026-07-21T12:00:00.000Z"); };
taipeiYyyyMmDd_ = function () { return TARGET_DATE; };
nowIso_ = function () { return new Date(nowCursorMs).toISOString(); };
setPreflightMode = function (value) {
  preflightMode = value || "";
};
getMainRefSha_ = function () {
  if (preflightMode === "main_sha") {
    throw new Error("main SHA unavailable");
  }
  return mainShaValue;
};
listWorkflowRuns_ = function (workflowFile, perPage) {
  return { workflow_runs: correlationRuns.slice() };
};
latestWorkflowRunId_ = function (workflowFile) {
  if (preflightMode === "baseline_run") {
    throw new Error("latest workflow run id unavailable");
  }
  return 0;
};
findCorrelatedWorkflowRuns_ = function (
  workflowFile,
  baselineRunId,
  dispatchedAt,
  expectedHeadSha,
  expectedDisplayTitle
) {
  if (correlationApiFailureMode === "list_failure") {
    throw new Error("simulated correlation API failure");
  }
  const resolvedExpectedTitle =
    expectedDisplayTitle === undefined ? null : String(expectedDisplayTitle);
  return correlationRuns.filter(function (run) {
    if (!run || run.id === undefined) {
      return false;
    }
    if (expectedDisplayTitle && String(run.display_title || "") !== resolvedExpectedTitle) {
      return false;
    }
    if (expectedHeadSha && String(run.head_sha || "") !== String(expectedHeadSha)) {
      return false;
    }
    return true;
  });
};
getWorkflowRun_ = function (runId) {
  const key = String(runId);
  if (!(key in workflowRuns)) {
    throw new Error("workflow run not found: " + key);
  }
  return workflowRuns[key];
};
dispatchWorkflow_ = function (workflow, inputs) {
  dispatches.push({ workflow: workflow, inputs: inputs });
  if (dispatchError) {
    throw dispatchError;
  }
  return { statusCode: 204, responseBody: "ok" };
};
responsePreview_ = function (body) { return body ? String(body) : ""; };
readEveningDataOnlyMarketSession_ = function () {
  return marketSessionProvider();
};

  function workflowRun(id, status, conclusion, headSha, displayTitle) {
    const resolvedDisplayTitle =
      displayTitle === undefined ? buildHarnessDefaultRunDisplayTitle_() : displayTitle;
    return {
      id: String(id),
      status: status,
      conclusion: conclusion,
      head_sha: headSha || BASE_SHA,
      display_title: resolvedDisplayTitle,
      html_url: "https://example/" + String(id),
    };
  }

function requireBehavior(condition, message) {
  if (!condition) {
    throw new Error(message);
  }
}

function runInvocation(label) {
  const beforeDispatch = dispatches.length;
  let threw = false;
  let message = "";
  try {
    triggerEveningDataOnlyRepair();
  } catch (error) {
    threw = true;
    message = String(error.message || error);
  }
  const state = readEveningDataOnlyRepairState_();
  const history = readEveningDataOnlyRepairDispatchHistory_();
  return {
    label: label,
    threw: threw,
    error: message,
    dispatches: dispatches.length - beforeDispatch,
    state: state,
    history: history,
  };
}

function includesAttempt(history, attempt) {
  for (let i = 0; i < history.length; i++) {
    if (
      history[i].target_date === TARGET_DATE &&
      history[i].workflow === WORKFLOW &&
      history[i].attempt_count === attempt
    ) {
      return true;
    }
  }
  return false;
}

let step;
resetHarness();
setPreflightMode("baseline_run");
step = runInvocation("attempt1_preflight_error");
requireBehavior(step.threw, step.label + " should throw on preflight baseline run id failure");
requireBehavior(step.dispatches === 0, step.label + " should not POST on preflight error");
requireBehavior(
  step.state === null,
  step.label + " should not persist authoritative state after initial preflight failure"
);
requireBehavior(
  Array.isArray(step.history) && step.history.length === 0,
  step.label + " should not persist dispatch history row on initial preflight failure"
);

setPreflightMode("");
const queuedRunForPreflightRetry = workflowRun("111", "in_progress", null, BASE_SHA);
setCorrelationRuns([queuedRunForPreflightRetry]);
setWorkflowRuns({ "111": queuedRunForPreflightRetry });
step = runInvocation("attempt1_preflight_retry");
requireBehavior(!step.threw, step.label + " should recover on preflight success");
requireBehavior(step.dispatches === 1, step.label + " should POST once after preflight retry");
requireBehavior(step.state && step.state.phase === "dispatched", step.label + " should be dispatched after recovery");
requireBehavior(step.state && step.state.attempt_count === 1, step.label + " should remain attempt 1");

resetHarness();
setHistoryPropertyFailureMode("get");
setCorrelationRuns([workflowRun("111", "in_progress", null, BASE_SHA)]);
setWorkflowRuns({ "111": workflowRun("111", "in_progress", null, BASE_SHA) });
step = runInvocation("history_get_failure");
requireBehavior(!step.threw, step.label + " should still dispatch when history get fails");
requireBehavior(step.state && step.state.phase === "dispatched", step.label + " should dispatch by state/correlation path");
requireBehavior(step.dispatches === 1, step.label + " should POST once with history get failure");
setHistoryPropertyFailureMode("");

resetHarness();
setHistoryPropertyFailureMode("parse");
setCorrelationRuns([workflowRun("112", "in_progress", null, BASE_SHA)]);
setWorkflowRuns({ "112": workflowRun("112", "in_progress", null, BASE_SHA) });
step = runInvocation("history_parse_failure");
requireBehavior(!step.threw, step.label + " should still dispatch when history parse fails");
requireBehavior(step.state && step.state.phase === "dispatched", step.label + " should dispatch by state/correlation path with parse failure");
requireBehavior(step.dispatches === 1, step.label + " should POST once with history parse failure");
setHistoryPropertyFailureMode("");

resetHarness();
setHistoryPropertyFailureMode("set");
setCorrelationRuns([workflowRun("113", "in_progress", null, BASE_SHA)]);
setWorkflowRuns({ "113": workflowRun("113", "in_progress", null, BASE_SHA) });
step = runInvocation("history_set_failure");
requireBehavior(!step.threw, step.label + " should still dispatch when history set fails");
requireBehavior(step.state && step.state.phase === "dispatched", step.label + " should dispatch by state/correlation path with set failure");
requireBehavior(step.dispatches === 1, step.label + " should POST once with history set failure");
setHistoryPropertyFailureMode("");

  setState({
    target_date: TARGET_DATE,
    workflow: WORKFLOW,
    attempt_count: 1,
    phase: "run_completed_non_success",
    baseline_run_id: "200",
    workflow_main_sha: BASE_SHA,
    workflow_run_id: "201",
    workflow_run_head_sha: BASE_SHA,
    workflow_run_status: "completed",
    workflow_run_conclusion: "failure",
    dispatch_correlation_id: "evening-" + TARGET_DATE + "-attempt-1-u1",
    expected_run_display_title: buildHarnessDisplayTitle(1),
  });
    setWorkflowRuns({ "201": workflowRun("201", "completed", "failure", BASE_SHA, buildHarnessDisplayTitle(1)) });
    setPreflightMode("baseline_run");
    step = runInvocation("attempt2_preflight_error");
    requireBehavior(step.threw, step.label + " should throw on attempt 2 preflight baseline run id failure");
    requireBehavior(step.dispatches === 0, step.label + " should not POST on attempt 2 preflight error");
    requireBehavior(step.state && step.state.phase === "run_completed_non_success", step.label + " should remain retryable attempt 2 state");
    requireBehavior(step.state && step.state.attempt_count === 1, step.label + " should keep attempt 1 evidence");
    requireBehavior(step.state && step.state.workflow_run_id === "201", step.label + " should retain prior run id");
requireBehavior(step.state && step.state.workflow_run_conclusion === "failure", step.label + " should retain prior failure conclusion");
requireBehavior(step.state && includesAttempt(step.history, 1), step.label + " should keep attempt 1 history");
requireBehavior(!includesAttempt(step.history, 2), step.label + " should not create attempt 2 before preflight success");

    setPreflightMode("");
    setCorrelationRuns([workflowRun("202", "in_progress", null, BASE_SHA)]);
    setWorkflowRuns({
      "201": workflowRun("201", "completed", "failure", BASE_SHA, buildHarnessDisplayTitle(1)),
      "202": workflowRun("202", "in_progress", null, BASE_SHA, buildHarnessDisplayTitle(2)),
    });
    step = runInvocation("attempt2_preflight_retry");
requireBehavior(!step.threw, step.label + " should recover on attempt 2 preflight success");
requireBehavior(step.dispatches === 1, step.label + " should POST once for attempt 2");
requireBehavior(step.state && step.state.phase === "dispatched", step.label + " should be dispatched for attempt 2");
requireBehavior(step.state && step.state.attempt_count === 2, step.label + " should be attempt 2");

resetHarness();
  setStateWithEveningIdentity({
  target_date: TARGET_DATE,
  workflow: WORKFLOW,
  attempt_count: 1,
  phase: "dispatching",
  baseline_run_id: "200",
  workflow_main_sha: BASE_SHA,
  dispatched_at: "2026-07-21T20:00:00.000Z",
});
setCorrelationRuns([workflowRun("401", "in_progress", null, BASE_SHA)]);
setWorkflowRuns({ "401": workflowRun("401", "in_progress", null, BASE_SHA) });
setCorrelationApiFailureMode("list_failure");
step = runInvocation("dispatching_no_runid_correlation_api_error");
requireBehavior(step.threw, step.label + " should throw when correlation API is unavailable");
requireBehavior(step.state && step.state.phase === "dispatch_uncertain", step.label + " should become dispatch_uncertain");
requireBehavior(step.state && step.state.attempt_count === 1, step.label + " should keep attempt 1");
requireBehavior(step.dispatches === 0, step.label + " should not POST when recovery correlation lookup fails");
setCorrelationApiFailureMode("");
setCorrelationRuns([workflowRun("501", "completed", "failure", BASE_SHA)]);
setWorkflowRuns({ "501": workflowRun("501", "completed", "failure", BASE_SHA) });
step = runInvocation("dispatching_no_runid_correlation_api_error_reinvoke");
requireBehavior(!step.threw, step.label + " should stay fail-closed after correlation API recovery");
requireBehavior(step.state && step.state.phase === "dispatch_uncertain", step.label + " should remain dispatch_uncertain");
requireBehavior(step.state && step.state.attempt_count === 1, step.label + " should keep attempt count");
requireBehavior(step.dispatches === 0, step.label + " should not POST on reinvoke");

resetHarness();
const queuedRun = workflowRun("111", "in_progress", null, BASE_SHA);
setCorrelationRuns([queuedRun]);
setWorkflowRuns({ "111": queuedRun });
step = runInvocation("attempt1_inflight");
requireBehavior(!step.threw, step.label + " should not throw on first dispatch: " + step.error);
requireBehavior(step.dispatches === 1, step.label + " must POST once");
requireBehavior(step.state && step.state.phase === "dispatched", step.label + " should be dispatched");

step = runInvocation("attempt1_inflight_reinvoke");
requireBehavior(!step.threw, step.label + " should not throw when inflight is seen");
requireBehavior(step.dispatches === 0, step.label + " must not re-post for inflight state");
requireBehavior(step.state && step.state.phase === "dispatched", step.label + " should stay dispatched");

const successRun = workflowRun("111", "completed", "success", BASE_SHA);
setWorkflowRuns({ "111": successRun });
setCorrelationRuns([successRun]);
step = runInvocation("attempt1_success");
requireBehavior(!step.threw, step.label + " should not throw on completed success");
requireBehavior(step.dispatches === 0, step.label + " must not re-post after success");
requireBehavior(step.state && step.state.phase === "duplicate_skipped", step.label + " should mark duplicate_skipped");
const successState = step.state;

step = runInvocation("attempt1_success_reinvoke");
requireBehavior(!step.threw, step.label + " should not throw on duplicate_skipped");
requireBehavior(step.dispatches === 0, step.label + " should stay no POST after duplicate_skipped");
setState(successState);
setCorrelationRuns([successRun]);
setWorkflowRuns({ "111": successRun });
step = runInvocation("attempt1_success_reinvoke_with_state");
requireBehavior(!step.threw, step.label + " should remain fail-closed after duplicate_skipped");
requireBehavior(step.dispatches === 0, step.label + " should still not POST after duplicate_skipped");
requireBehavior(step.state && step.state.phase === "duplicate_skipped", step.label + " should remain duplicate_skipped");

resetHarness();
const firstFailure = workflowRun("201", "completed", "failure", BASE_SHA);
setCorrelationRuns([firstFailure]);
setWorkflowRuns({ "201": firstFailure });
step = runInvocation("attempt1_failure");
requireBehavior(!step.threw, step.label + " should recover to run_completed_non_success");
requireBehavior(step.dispatches === 1, step.label + " must POST once");
requireBehavior(step.state && step.state.phase === "run_completed_non_success", step.label + " should be non-success");
requireBehavior(step.state && step.state.attempt_count === 1, step.label + " should stay attempt 1");
const attempt1FailureState = step.state;
requireBehavior(attempt1FailureState && attempt1FailureState.workflow_run_id === "201", step.label + " should persist first failure run id");
requireBehavior(includesAttempt(step.history, 1), step.label + " should write attempt 1 history row");

setPreflightMode("baseline_run");
step = runInvocation("attempt2_preflight_error_after_attempt1_failure");
requireBehavior(step.threw, step.label + " should throw on attempt 2 preflight failure");
requireBehavior(step.dispatches === 0, step.label + " should not POST during attempt 2 preflight failure");
requireBehavior(step.state && step.state.phase === "run_completed_non_success", step.label + " should stay at attempt 1");
requireBehavior(step.state && step.state.attempt_count === 1, step.label + " should keep attempt 1 attempt_count");
requireBehavior(step.state && step.state.workflow_run_id === "201", step.label + " should keep attempt 1 run id");
requireBehavior(step.state && step.state.workflow_run_conclusion === "failure", step.label + " should keep attempt 1 failure conclusion");
requireBehavior(includesAttempt(step.history, 1), step.label + " should still have attempt 1 history");
requireBehavior(!includesAttempt(step.history, 2), step.label + " should not create attempt 2 preflight history row");
requireBehavior(
  step.history.some(
    function (entry) {
      return entry && entry.attempt_count === 1 && entry.workflow_run_id === "201" && entry.workflow_run_conclusion === "failure";
    }
  ),
  step.label + " should preserve attempt 1 terminal evidence"
);

setPreflightMode("");
const secondAttempt = workflowRun("202", "in_progress", null, BASE_SHA);
setCorrelationRuns([secondAttempt]);
setWorkflowRuns({
  "201": firstFailure,
  "202": secondAttempt,
});
step = runInvocation("attempt2_dispatch");
requireBehavior(!step.threw, step.label + " should dispatch attempt 2");
requireBehavior(step.dispatches === 1, step.label + " should POST once for attempt 2");
requireBehavior(step.state && step.state.phase === "dispatched", step.label + " should be dispatched");
requireBehavior(step.state && step.state.attempt_count === 2, step.label + " should be attempt 2");
requireBehavior(includesAttempt(step.history, 1), "history must retain attempt 1");
requireBehavior(includesAttempt(step.history, 2), "history must retain attempt 2");
requireBehavior(step.state.workflow_run_id !== "201", step.label + " should not bind attempt 2 to stale attempt 1 run id");

const attempt2FailureState = step.state;
attempt2FailureState.phase = "run_completed_non_success";
attempt2FailureState.workflow_run_status = "completed";
attempt2FailureState.workflow_run_conclusion = "failure";
attempt2FailureState.workflow_run_id = "202";
setState(attempt2FailureState);
setCorrelationRuns([]);
setWorkflowRuns({
  "201": firstFailure,
  "202": workflowRun("202", "completed", "failure", BASE_SHA, buildHarnessDisplayTitle(2)),
});
step = runInvocation("attempt2_max");
requireBehavior(step.threw, step.label + " should throw on max attempts");
requireBehavior(step.state && step.state.phase === "max_attempts_exceeded", step.label + " should be max_attempts_exceeded");
requireBehavior(step.state && step.state.attempt_count === 2, step.label + " should remain at attempt 2");
requireBehavior(step.dispatches === 0, step.label + " must not POST again after max attempts");

resetHarness();
  setStateWithEveningIdentity({
  target_date: TARGET_DATE,
  workflow: WORKFLOW,
  attempt_count: 1,
  phase: "run_completed_non_success",
  baseline_run_id: "200",
  workflow_main_sha: BASE_SHA,
  workflow_run_id: "201",
  workflow_run_head_sha: BASE_SHA,
  workflow_run_status: "completed",
  workflow_run_conclusion: "failure",
  dispatched_at: "2026-07-21T20:00:00.000Z",
});
setWorkflowRuns({});
setCorrelationRuns([workflowRun("1000", "completed", "failure", BASE_SHA)]);
step = runInvocation("run_completed_non_success_direct_lookup_error_with_different_id_candidate");
requireBehavior(!step.threw, step.label + " should stay fail-closed for run_completed_non_success without exact same run");
requireBehavior(step.state && step.state.phase === "run_completed_non_success", step.label + " should remain run_completed_non_success");
requireBehavior(step.state && step.state.attempt_count === 1, step.label + " should keep attempt 1");
requireBehavior(step.state && step.state.workflow_run_id === "201", step.label + " should keep authoritative run id 201");
requireBehavior(step.dispatches === 0, step.label + " should not POST for non-exact run");
step = runInvocation("run_completed_non_success_direct_lookup_error_with_different_id_candidate_reinvoke");
requireBehavior(!step.threw, step.label + " should remain fail-closed");
requireBehavior(step.state && step.state.phase === "run_completed_non_success", step.label + " should remain run_completed_non_success");
requireBehavior(step.state && step.state.workflow_run_id === "201", step.label + " should keep authoritative run id 201");
requireBehavior(step.dispatches === 0, step.label + " should still avoid POST on reinvoke");

resetHarness();
const queuedHistoryFailure = [
  {
    target_date: TARGET_DATE,
    workflow: WORKFLOW,
    attempt_count: 2,
    phase: "run_completed_non_success",
    workflow_run_id: "999",
    workflow_run_conclusion: "failure",
    workflow_run_head_sha: BASE_SHA,
  },
];
setHistory(queuedHistoryFailure);
setCorrelationRuns([workflowRun("401", "in_progress", null, BASE_SHA)]);
setWorkflowRuns({ "401": workflowRun("401", "in_progress", null, BASE_SHA) });
step = runInvocation("history_only_forged_attempt_2_not_short_circuit");
requireBehavior(!step.threw, step.label + " should not use history-only terminal row as authoritative");
requireBehavior(step.dispatches === 1, step.label + " should dispatch when only history is present");
requireBehavior(step.state && step.state.phase === "dispatched", step.label + " should be dispatched on first attempt");
requireBehavior(step.state && step.state.attempt_count === 1, step.label + " should start at attempt 1");
requireBehavior(includesAttempt(step.history, 2), "forged attempt 2 history row should remain");
requireBehavior(includesAttempt(step.history, 1), "new attempt 1 history row should be recorded");

resetHarness();
  setStateWithEveningIdentity({
  target_date: TARGET_DATE,
  workflow: WORKFLOW,
  attempt_count: 1,
  phase: "dispatching",
  baseline_run_id: "200",
  workflow_main_sha: BASE_SHA,
  workflow_run_id: "999",
  dispatched_at: "2026-07-21T20:00:00.000Z",
  workflow_run_head_sha: ALT_SHA,
});
setWorkflowRuns({ "999": workflowRun("999", "completed", "success", ALT_SHA) });
setCorrelationRuns([]);
step = runInvocation("head_sha_mismatch");
requireBehavior(step.threw, step.label + " should throw on head SHA mismatch");
requireBehavior(step.state && step.state.phase === "dispatch_ambiguous", step.label + " should be dispatch_ambiguous");
requireBehavior(step.dispatches === 0, step.label + " must not POST on mismatch");
step = runInvocation("head_sha_mismatch_reinvoke");
requireBehavior(!step.threw, step.label + " should stay fail-closed after head SHA mismatch");
requireBehavior(step.dispatches === 0, step.label + " should remain no POST on mismatch reinvoke");
requireBehavior(step.state && step.state.phase === "dispatch_ambiguous", step.label + " should remain dispatch_ambiguous");

resetHarness();
  setStateWithEveningIdentity({
  target_date: TARGET_DATE,
  workflow: WORKFLOW,
  attempt_count: 1,
  phase: "dispatching",
  baseline_run_id: "200",
  workflow_main_sha: BASE_SHA,
  dispatched_at: "2026-07-21T20:00:00.000Z",
});
setCorrelationRuns([
  workflowRun("601", "completed", "success", BASE_SHA),
  workflowRun("602", "completed", "success", BASE_SHA),
]);
setWorkflowRuns({
  "601": workflowRun("601", "completed", "success", BASE_SHA),
  "602": workflowRun("602", "completed", "success", BASE_SHA),
});
step = runInvocation("multiple_correlation_ambiguity");
requireBehavior(step.threw, step.label + " should throw on multiple matching workflow runs");
requireBehavior(step.state && step.state.phase === "dispatch_ambiguous", step.label + " should be dispatch_ambiguous");
requireBehavior(step.dispatches === 0, step.label + " should not POST when ambiguous");
step = runInvocation("multiple_correlation_ambiguity_reinvoke");
requireBehavior(!step.threw, step.label + " should stay fail-closed on reinvoke");
requireBehavior(step.dispatches === 0, step.label + " should not POST on reinvoke");
requireBehavior(step.state && step.state.phase === "dispatch_ambiguous", step.label + " should remain dispatch_ambiguous");

resetHarness();
setCorrelationRuns([workflowRun("301", "in_progress", null, BASE_SHA)]);
setWorkflowRuns({ "301": workflowRun("301", "in_progress", null, BASE_SHA) });
dispatchError = new Error("network failure");
step = runInvocation("dispatch_exception");
requireBehavior(step.threw, step.label + " must throw on dispatch exception");
requireBehavior(step.dispatches === 1, step.label + " should record one attempted dispatch");
requireBehavior(step.state && step.state.phase === "dispatch_uncertain", step.label + " should enter dispatch_uncertain");

dispatchError = null;
setCorrelationRuns([]);
setNow("2026-07-21T20:45:00.000Z");
step = runInvocation("dispatch_uncertain_followup");
requireBehavior(!step.threw, step.label + " should stay fail-closed");
requireBehavior(step.state && step.state.phase === "dispatch_uncertain", step.label + " should stay dispatch_uncertain");
requireBehavior(step.dispatches === 0, step.label + " should not re-dispatch");

resetHarness();
setCorrelationApiFailureMode("list_failure");
step = runInvocation("polling_api_error_after_post");
requireBehavior(step.threw, step.label + " should throw when polling correlation API fails");
requireBehavior(step.dispatches === 1, step.label + " should record one dispatch");
requireBehavior(step.state && step.state.phase === "dispatch_uncertain", step.label + " should become dispatch_uncertain");
requireBehavior(step.state && step.state.attempt_count === 1, step.label + " should keep attempt 1");
setCorrelationApiFailureMode("");
setCorrelationRuns([workflowRun("701", "completed", "failure", BASE_SHA)]);
setWorkflowRuns({ "701": workflowRun("701", "completed", "failure", BASE_SHA) });
step = runInvocation("polling_api_error_after_post_reinvoke");
requireBehavior(!step.threw, step.label + " should stay fail-closed after polling API recovery");
requireBehavior(step.state && step.state.phase === "dispatch_uncertain", step.label + " should remain dispatch_uncertain");
requireBehavior(step.state && step.state.attempt_count === 1, step.label + " should keep attempt count");
requireBehavior(step.dispatches === 0, step.label + " should remain no-POST on reinvoke");

resetHarness();
  setStateWithEveningIdentity({
  target_date: TARGET_DATE,
  workflow: WORKFLOW,
  attempt_count: 1,
  phase: "dispatching",
  baseline_run_id: "200",
  workflow_main_sha: BASE_SHA,
  workflow_run_id: "missing",
  dispatched_at: "2026-07-21T20:00:00.000Z",
});
setCorrelationRuns([]);
setWorkflowRuns({});
setNow("2026-07-21T20:20:00.000Z");
step = runInvocation("api_error_uncertain");
requireBehavior(step.threw, step.label + " should throw when recovery API fails");
requireBehavior(step.state && step.state.phase === "dispatch_uncertain", step.label + " should be dispatch_uncertain");
requireBehavior(step.dispatches === 0, step.label + " should not POST after API uncertainty");

    step = runInvocation("api_error_uncertain_reinvoke");
    requireBehavior(!step.threw, step.label + " should stay fail-closed after uncertain API");
    requireBehavior(step.state && step.state.phase === "dispatch_uncertain", step.label + " should remain dispatch_uncertain");
    requireBehavior(step.dispatches === 0, step.label + " should not POST on uncertainty reinvoke");
    setWorkflowRuns({ "missing": workflowRun("missing", "completed", "failure", BASE_SHA) });
    step = runInvocation("api_error_uncertain_reinvoke_failed_lookup");
    requireBehavior(!step.threw, step.label + " should remain fail-closed on failed lookup recovery");
    requireBehavior(step.state && step.state.phase === "dispatch_uncertain", step.label + " should stay dispatch_uncertain after direct failure recovery");
    requireBehavior(step.state && step.state.attempt_count === 1, step.label + " should keep attempt 1");
    requireBehavior(step.dispatches === 0, step.label + " should still not POST after API uncertainty with failed lookup");

    resetHarness();
    setStateWithEveningIdentity({
      target_date: TARGET_DATE,
      workflow: WORKFLOW,
      attempt_count: 1,
      phase: "dispatch_uncertain",
      baseline_run_id: "200",
      workflow_main_sha: BASE_SHA,
      workflow_run_id: "801",
      workflow_run_head_sha: BASE_SHA,
      dispatched_at: "2026-07-21T20:00:00.000Z",
    });
    setCorrelationRuns([]);
    setWorkflowRuns({});
    step = runInvocation("dispatch_uncertain_recovery_fallback_failed_run");
    requireBehavior(!step.threw, step.label + " should not throw for dispatch_uncertain terminal state");
    requireBehavior(step.state && step.state.phase === "dispatch_uncertain", step.label + " should stay dispatch_uncertain");
    requireBehavior(step.state && step.state.attempt_count === 1, step.label + " should keep attempt 1");
    requireBehavior(step.dispatches === 0, step.label + " should not POST from dispatch_uncertain");
    setWorkflowRuns({ "801": workflowRun("801", "completed", "failure", BASE_SHA) });
    step = runInvocation("dispatch_uncertain_recovery_fallback_failed_run_reinvoke");
    requireBehavior(!step.threw, step.label + " should stay fail-closed when failed run is now discoverable");
    requireBehavior(step.state && step.state.phase === "dispatch_uncertain", step.label + " should remain dispatch_uncertain");
    requireBehavior(step.state && step.state.attempt_count === 1, step.label + " should not increase attempt count");
    requireBehavior(step.dispatches === 0, step.label + " should stay 0 POST");

    resetHarness();
    setStateWithEveningIdentity({
      target_date: TARGET_DATE,
      workflow: WORKFLOW,
      attempt_count: 1,
      phase: "dispatch_ambiguous",
      baseline_run_id: "200",
      workflow_main_sha: BASE_SHA,
      workflow_run_id: "901",
      workflow_run_head_sha: BASE_SHA,
      dispatched_at: "2026-07-21T20:00:00.000Z",
    });
    setCorrelationRuns([]);
    setWorkflowRuns({});
    step = runInvocation("dispatch_ambiguous_recovery_fallback_failed_run");
    requireBehavior(!step.threw, step.label + " should not throw for dispatch_ambiguous terminal state");
    requireBehavior(step.state && step.state.phase === "dispatch_ambiguous", step.label + " should stay dispatch_ambiguous");
    requireBehavior(step.state && step.state.attempt_count === 1, step.label + " should keep attempt 1");
    requireBehavior(step.dispatches === 0, step.label + " should not POST from dispatch_ambiguous");
    setWorkflowRuns({ "901": workflowRun("901", "completed", "failure", BASE_SHA) });
    step = runInvocation("dispatch_ambiguous_recovery_fallback_failed_run_reinvoke");
    requireBehavior(!step.threw, step.label + " should stay fail-closed when failed run is now discoverable");
    requireBehavior(step.state && step.state.phase === "dispatch_ambiguous", step.label + " should remain dispatch_ambiguous");
    requireBehavior(step.state && step.state.attempt_count === 1, step.label + " should not increase attempt count");
    requireBehavior(step.dispatches === 0, step.label + " should stay 0 POST");

    resetHarness();
    setStateWithEveningIdentity({
      target_date: TARGET_DATE,
      workflow: WORKFLOW,
  attempt_count: 1,
  phase: "dispatching",
  baseline_run_id: "200",
  workflow_main_sha: BASE_SHA,
  dispatched_at: "not-a-timestamp",
});
setCorrelationRuns([]);
setWorkflowRuns({});
step = runInvocation("invalid_dispatched_at");
requireBehavior(step.threw, step.label + " should throw on invalid dispatched_at");
requireBehavior(step.state && step.state.phase === "dispatch_uncertain", step.label + " should become dispatch_uncertain");
requireBehavior(step.dispatches === 0, step.label + " should avoid POST for invalid dispatched_at");
step = runInvocation("invalid_dispatched_at_reinvoke");
requireBehavior(!step.threw, step.label + " should stay fail-closed on reinvoke");
requireBehavior(step.state && step.state.phase === "dispatch_uncertain", step.label + " should remain dispatch_uncertain");
requireBehavior(step.dispatches === 0, step.label + " should still avoid POST on reinvoke");

resetHarness();
    setStateWithEveningIdentity({
  target_date: TARGET_DATE,
  workflow: WORKFLOW,
  attempt_count: 1,
  phase: "dispatching",
  baseline_run_id: "200",
  workflow_main_sha: BASE_SHA,
});
setCorrelationRuns([]);
setWorkflowRuns({});
step = runInvocation("missing_dispatched_at");
requireBehavior(step.threw, step.label + " should throw on missing dispatched_at");
requireBehavior(step.state && step.state.phase === "dispatch_uncertain", step.label + " should become dispatch_uncertain");
requireBehavior(step.dispatches === 0, step.label + " should avoid POST for missing dispatched_at");
  step = runInvocation("missing_dispatched_at_reinvoke");
  requireBehavior(!step.threw, step.label + " should stay fail-closed on reinvoke");
  requireBehavior(step.state && step.state.phase === "dispatch_uncertain", step.label + " should remain dispatch_uncertain");
  requireBehavior(step.dispatches === 0, step.label + " should still avoid POST on reinvoke");

  resetHarness();
  setStateWithEveningIdentity({
    target_date: TARGET_DATE,
    workflow: WORKFLOW,
    attempt_count: 1,
    phase: "dispatching",
    baseline_run_id: "200",
    workflow_main_sha: BASE_SHA,
    workflow_run_id: "701",
    dispatched_at: null,
    dispatch_correlation_id: "mismatch-token",
  });
  setCorrelationRuns([]);
  setWorkflowRuns({
    "701": workflowRun("701", "completed", "failure", BASE_SHA, "workflow-title-different"),
  });
  step = runInvocation("identity_mismatch_token_title");
  requireBehavior(!step.threw, step.label + " should fail closed on title contract mismatch");
  requireBehavior(step.state && step.state.phase === "dispatch_ambiguous", step.label + " should become dispatch_ambiguous");
  requireBehavior(step.dispatches === 0, step.label + " should avoid POST when title mismatches");
  step = runInvocation("identity_mismatch_token_title_reinvoke");
  requireBehavior(!step.threw, step.label + " should remain fail-closed after title mismatch");
  requireBehavior(step.state && step.state.phase === "dispatch_ambiguous", step.label + " should remain dispatch_ambiguous");
  requireBehavior(step.dispatches === 0, step.label + " should still avoid POST on reinvoke");

  resetHarness();
  setState({
    target_date: TARGET_DATE,
    workflow: WORKFLOW,
    attempt_count: 1,
    phase: "dispatching",
    baseline_run_id: "200",
    workflow_main_sha: BASE_SHA,
    workflow_run_id: "702",
    dispatched_at: null,
  });
  setCorrelationRuns([]);
  setWorkflowRuns({
    "702": workflowRun("702", "completed", "failure", BASE_SHA),
  });
  step = runInvocation("identity_mismatch_missing_token");
  requireBehavior(!step.threw, step.label + " should fail closed when token is missing");
  requireBehavior(step.state && step.state.phase === "dispatch_ambiguous", step.label + " should become dispatch_ambiguous");
  requireBehavior(step.dispatches === 0, step.label + " should avoid POST without token");
  step = runInvocation("identity_mismatch_missing_token_reinvoke");
  requireBehavior(!step.threw, step.label + " should remain fail-closed after missing token");
  requireBehavior(step.state && step.state.phase === "dispatch_ambiguous", step.label + " should remain dispatch_ambiguous");
  requireBehavior(step.dispatches === 0, step.label + " should still avoid POST on reinvoke");

  resetHarness();
  setState({
    target_date: TARGET_DATE,
    workflow: WORKFLOW,
    attempt_count: 1,
    phase: "dispatched",
    baseline_run_id: "200",
    workflow_main_sha: BASE_SHA,
    workflow_run_id: "703",
    dispatched_at: null,
    dispatch_correlation_id: "token-dispatched-phase",
    expected_run_display_title: buildEveningDataOnlyRunDisplayTitle_("other-token"),
  });
  setCorrelationRuns([]);
  setWorkflowRuns({
    "703": workflowRun("703", "completed", "failure", BASE_SHA, "workflow-title-different"),
  });
  step = runInvocation("identity_mismatch_dispatched_phase");
  requireBehavior(!step.threw, step.label + " should fail closed on dispatched phase mismatch");
  requireBehavior(step.state && step.state.phase === "dispatch_ambiguous", step.label + " should become dispatch_ambiguous");
  requireBehavior(step.dispatches === 0, step.label + " should avoid POST when dispatched phase has identity mismatch");
  step = runInvocation("identity_mismatch_dispatched_phase_reinvoke");
  requireBehavior(!step.threw, step.label + " should remain fail-closed after dispatched identity mismatch");
  requireBehavior(step.state && step.state.phase === "dispatch_ambiguous", step.label + " should remain dispatch_ambiguous");
  requireBehavior(step.dispatches === 0, step.label + " should still avoid POST on reinvoke");

  resetHarness();
  currentDate_ = function () { return new Date("2026-07-19T12:00:00.000Z"); };
setCorrelationRuns([]);
step = runInvocation("weekend_skip");
requireBehavior(!step.threw, step.label + " should not throw on weekend guard");
requireBehavior(step.dispatches === 0, step.label + " must skip weekend");
requireBehavior(step.state && step.state.phase === "skipped_weekend", step.label + " should persist skipped_weekend");

resetHarness();
currentDate_ = function () { return new Date("2026-07-21T12:00:00.000Z"); };
marketSessionProvider = function () { return { assessment_date: TARGET_DATE, market_status: "closed_scheduled" }; };
setCorrelationRuns([]);
step = runInvocation("closed_scheduled_skip");
requireBehavior(!step.threw, step.label + " should not throw on closed_scheduled");
requireBehavior(step.dispatches === 0, step.label + " should skip closed_scheduled");
requireBehavior(step.state && step.state.phase === "skipped_closed_market", step.label + " should persist skipped_closed_market");

resetHarness();
currentDate_ = function () { return new Date("2026-07-21T12:00:00.000Z"); };
marketSessionProvider = function () { return { assessment_date: TARGET_DATE, market_status: "closed_emergency" }; };
setCorrelationRuns([]);
step = runInvocation("closed_emergency_skip");
requireBehavior(!step.threw, step.label + " should not throw on closed_emergency");
requireBehavior(step.dispatches === 0, step.label + " should skip closed_emergency");
requireBehavior(step.state && step.state.phase === "skipped_closed_market", step.label + " should persist skipped_closed_market");

  resetHarness();
  currentDate_ = function () { return new Date("2026-07-21T12:00:00.000Z"); };
  setCorrelationRuns([workflowRun("401", "in_progress", null, BASE_SHA)]);
  setWorkflowRuns({ "401": workflowRun("401", "in_progress", null, BASE_SHA) });
  marketSessionProvider = function () {
    return { assessment_date: "20260720", market_status: "closed_scheduled" };
  };
  step = runInvocation("stale_session_still_dispatch");
  requireBehavior(!step.threw, step.label + " should not throw: " + step.error);
  requireBehavior(
    step.state && step.state.phase === "dispatched",
    step.label + " should be dispatched but got phase=" + JSON.stringify(step.state)
  );
  requireBehavior(step.dispatches === 1, step.label + " should dispatch for stale market session");

resetHarness();
setCorrelationRuns([workflowRun("402", "in_progress", null, BASE_SHA)]);
setWorkflowRuns({ "402": workflowRun("402", "in_progress", null, BASE_SHA) });
marketSessionProvider = function () { return {}; };
step = runInvocation("missing_session_still_dispatch");
requireBehavior(step.dispatches === 1, step.label + " should dispatch when session is missing");

resetHarness();
setCorrelationRuns([workflowRun("403", "in_progress", null, BASE_SHA)]);
setWorkflowRuns({ "403": workflowRun("403", "in_progress", null, BASE_SHA) });
marketSessionProvider = function () { throw new Error("read failed"); };
  step = runInvocation("read_error_session_still_dispatch");
  requireBehavior(step.dispatches === 1, step.label + " should dispatch when session read fails");

  resetHarness();
  setStateWithEveningIdentity({
    target_date: TARGET_DATE,
    workflow: WORKFLOW,
    attempt_count: 1,
    phase: "duplicate_skipped",
  baseline_run_id: "200",
  workflow_main_sha: BASE_SHA,
  workflow_run_id: "999",
  workflow_run_head_sha: BASE_SHA,
  dispatched_at: "2026-07-21T20:00:00.000Z",
});
setWorkflowRuns({});
setCorrelationRuns([workflowRun("999", "completed", "failure", BASE_SHA)]);
step = runInvocation("success_state_direct_lookup_error_with_window_candidate");
requireBehavior(!step.threw, step.label + " should stay fail-closed for stale terminal state");
requireBehavior(step.state && step.state.phase === "duplicate_skipped", step.label + " should remain duplicate_skipped");
requireBehavior(step.dispatches === 0, step.label + " should not POST when direct lookup fails");
step = runInvocation("success_state_direct_lookup_error_with_window_candidate_reinvoke");
requireBehavior(!step.threw, step.label + " should remain fail-closed on reinvoke");
requireBehavior(step.state && step.state.phase === "duplicate_skipped", step.label + " should remain duplicate_skipped");
requireBehavior(step.dispatches === 0, step.label + " should still not POST on reinvoke");

process.stdout.write("evening-data-only-behavior-pass");
'''
    script = tmp_path / "apps_script_evening_data_only_behavior.js"
    script.write_text(source + "\n" + harness, encoding="utf-8")
    result = subprocess.run(
        [node, str(script)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout == "evening-data-only-behavior-pass"


def test_apps_script_tdcc_history_gap_repair_trigger_is_tuesday_monthly_guard() -> None:
    body = validate_apps_script_workflow_triggers.apps_script_function_body(
        "triggerTdccHistoryGapRepair"
    )
    install_body = validate_apps_script_workflow_triggers.apps_script_function_body(
        "installTdccHistoryGapRepairTrigger_"
    )

    assert 'dispatchWorkflow_("repair_tdcc_monthly_history_gaps.yml", {' in body
    assert 'universe: "chatgpt-top"' in body
    assert 'max_stocks: "80"' in body
    assert 'max_requests: "500"' in body
    assert 'rebuild_max_dates: "4"' in body
    assert "ScriptApp.WeekDay.TUESDAY" in install_body
    assert ".atHour(9)" in install_body


def test_apps_script_tdcc_chain_requires_success_main_evidence_before_dispatch() -> None:
    trigger_body = validate_apps_script_workflow_triggers.apps_script_function_body(
        "triggerTdccWeeklyReport"
    )
    orchestrator_body = validate_apps_script_workflow_triggers.apps_script_function_body(
        "orchestrateTdccIndividualRefresh"
    )
    evidence_body = validate_apps_script_workflow_triggers.apps_script_function_body(
        "readTdccPublishedEvidence_"
    )

    assert "tdcc_baseline_run_id" in trigger_body
    assert "tdcc_dispatched_at" in trigger_body
    assert "Utilities.sleep" not in trigger_body
    assert 'tdccRun.conclusion !== "success"' in orchestrator_body
    assert "readTdccPublishedEvidence_(tdccRun)" in orchestrator_body
    assert "mainEvidenceWindowExpired_(tdccRun.updated_at)" in orchestrator_body
    assert "TDCC_RUN_STATUS_PATH" in evidence_body
    assert "TDCC_VALIDATION_PATH" in evidence_body
    assert 'validation.status !== "pass"' in evidence_body
    assert "validation.date_contract.date_source" in evidence_body
    assert "TDCC_OFFICIAL_DATE_SOURCE" in evidence_body
    assert "assertCommitContained_" in evidence_body
    assert "getMainRefSha_" in evidence_body


def test_apps_script_tdcc_chain_is_idempotent_and_tracks_one_downstream_run() -> None:
    orchestrator_body = validate_apps_script_workflow_triggers.apps_script_function_body(
        "orchestrateTdccIndividualRefresh"
    )
    history_body = validate_apps_script_workflow_triggers.apps_script_function_body(
        "tdccDispatchAlreadyRecorded_"
    )
    identity_body = validate_apps_script_workflow_triggers.apps_script_function_body(
        "tdccChainIdentity_"
    )
    active_installer_body = validate_apps_script_workflow_triggers.apps_script_function_body(
        "installTdccActivePollTrigger_"
    )
    retry_installer_body = validate_apps_script_workflow_triggers.apps_script_function_body(
        "installTdccDataRetryTrigger_"
    )
    cleanup_body = validate_apps_script_workflow_triggers.apps_script_function_body(
        "removeTdccIndividualRefreshOrchestratorTriggers_"
    )
    install_all_body = validate_apps_script_workflow_triggers.apps_script_function_body(
        "installAllWorkflowTriggers"
    )
    downstream_evidence_body = (
        validate_apps_script_workflow_triggers.apps_script_function_body(
            "readWorkflowOutputEvidence_"
        )
    )

    assert "tdccDispatchAlreadyRecorded_" in orchestrator_body
    assert "state.chain_key" in orchestrator_body
    assert "state.downstream_baseline_run_id" in orchestrator_body
    assert "state.downstream_run_id" in orchestrator_body
    assert "state.tdcc_output_commit_sha" in orchestrator_body
    assert "dispatchWorkflow_(INDIVIDUAL_REFRESH_WORKFLOW)" in orchestrator_body
    assert "readWorkflowOutputEvidence_" in orchestrator_body
    assert "tdccChainIdentity_(runId, signalDate, outputCommitSha)" in history_body
    assert "item.chain_key === chainKey" in history_body
    assert "||" not in history_body
    assert "runId" in identity_body
    assert "signalDate" in identity_body
    assert "outputCommitSha" in identity_body
    assert "mainEvidenceWindowExpired_(downstreamRun.updated_at)" in orchestrator_body
    assert 'state.phase = "downstream_main_pending"' in orchestrator_body
    assert '.everyMinutes(TDCC_CHAIN_POLL_MINUTES)' in active_installer_body
    assert 'ScriptApp.newTrigger("resumeTdccIndividualRefreshRetry")' in retry_installer_body
    assert ".at(retryAt)" in retry_installer_body
    assert ".everyMinutes(" not in retry_installer_body
    assert 'removeTriggersForFunction_("orchestrateTdccIndividualRefresh")' in cleanup_body
    assert 'removeTriggersForFunction_("resumeTdccIndividualRefreshRetry")' in cleanup_body
    assert "removeTdccIndividualRefreshOrchestratorTriggers_();" in install_all_body
    assert "installTdccActivePollTrigger_();" not in install_all_body
    assert "runStatus.github_run_id" in downstream_evidence_body
    assert "runStatus.github_head_sha" in downstream_evidence_body
    assert "runStatus.official_signal_date" in downstream_evidence_body
    assert "runStatus.date_contract.date_source" in downstream_evidence_body


def test_apps_script_tdcc_chain_identity_is_retryable_after_failed_attempt(
    tmp_path: Path,
) -> None:
    node = resolve_test_node()

    source = (ROOT / "docs" / "apps_script_workflow_trigger.gs").read_text(
        encoding="utf-8"
    )
    harness = r'''
const properties = {};
global.PropertiesService = {
  getScriptProperties: function () {
    return {
      getProperty: function (key) { return properties[key] || null; },
      setProperty: function (key, value) { properties[key] = String(value); },
    };
  },
};

function requireBehavior(condition, message) {
  if (!condition) {
    throw new Error(message);
  }
}

const signalDate = "20260717";
const firstCommit = "a".repeat(40);
const correctedCommit = "b".repeat(40);
const firstChain = {
  chain_key: tdccChainIdentity_("1001", signalDate, firstCommit),
  tdcc_run_id: "1001",
  signal_date: signalDate,
  tdcc_head_sha: "c".repeat(40),
  tdcc_output_commit_sha: firstCommit,
  downstream_dispatched_at: "2026-07-18T08:00:00.000Z",
  downstream_conclusion: "failure",
  phase: "downstream_failed",
  error: "simulated downstream failure",
};
recordTdccDispatch_(firstChain);

requireBehavior(
  tdccDispatchAlreadyRecorded_("1001", signalDate, firstCommit),
  "the same exact chain must not dispatch twice"
);
requireBehavior(
  !tdccDispatchAlreadyRecorded_("1002", signalDate, firstCommit),
  "a new TDCC run must remain dispatchable after a failed same-date chain"
);
requireBehavior(
  !tdccDispatchAlreadyRecorded_("1001", signalDate, correctedCommit),
  "a corrected TDCC output commit must remain dispatchable for the same date"
);
process.stdout.write("behavior-pass");
'''
    script = tmp_path / "apps_script_chain_behavior.js"
    script.write_text(source + "\n" + harness, encoding="utf-8")
    result = subprocess.run(
        [node, str(script)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout == "behavior-pass"


def test_apps_script_recurring_and_tdcc_trigger_lifecycle_behavior(
    tmp_path: Path,
) -> None:
    node = resolve_test_node()

    source = (ROOT / "docs" / "apps_script_workflow_trigger.gs").read_text(
        encoding="utf-8"
    )
    harness = r'''
const properties = {};
const triggers = [];
const dispatches = [];

function removeArrayItem(array, item) {
  const index = array.indexOf(item);
  if (index >= 0) array.splice(index, 1);
}

function triggerBuilder(handler) {
  const spec = { handler: handler };
  const builder = {
    timeBased: function () { spec.timeBased = true; return builder; },
    everyMinutes: function (value) { spec.everyMinutes = value; return builder; },
    everyDays: function (value) { spec.everyDays = value; return builder; },
    everyWeeks: function (value) { spec.everyWeeks = value; return builder; },
    onWeekDay: function (value) { spec.onWeekDay = value; return builder; },
    atHour: function (value) { spec.atHour = value; return builder; },
    nearMinute: function (value) { spec.nearMinute = value; return builder; },
    inTimezone: function (value) { spec.timezone = value; return builder; },
    at: function (value) { spec.at = value; return builder; },
    create: function () {
      const trigger = Object.assign({}, spec, {
        getHandlerFunction: function () { return handler; },
        getEventType: function () { return "CLOCK"; },
        getTriggerSource: function () { return "CLOCK"; },
      });
      triggers.push(trigger);
      return trigger;
    },
  };
  return builder;
}

global.ScriptApp = {
  WeekDay: {
    SUNDAY: "SUNDAY",
    TUESDAY: "TUESDAY",
    SATURDAY: "SATURDAY",
  },
  newTrigger: triggerBuilder,
  getProjectTriggers: function () { return triggers.slice(); },
  deleteTrigger: function (trigger) { removeArrayItem(triggers, trigger); },
};
global.PropertiesService = {
  getScriptProperties: function () {
    return {
      getProperty: function (key) { return properties[key] || null; },
      setProperty: function (key, value) { properties[key] = String(value); },
    };
  },
};
global.LockService = {
  getScriptLock: function () {
    return { waitLock: function () {}, releaseLock: function () {} };
  },
};
global.Logger = { log: function () {} };

latestWorkflowRunId_ = function () { return "100"; };
getMainRefSha_ = function () { return "a".repeat(40); };
taipeiYyyyMmDd_ = function () { return "20260718"; };
nowIso_ = function () { return new Date().toISOString(); };
dispatchWorkflow_ = function (workflow, inputs) {
  dispatches.push({ workflow: workflow, inputs: inputs || {} });
  return { statusCode: 204 };
};

function requireBehavior(condition, message) {
  if (!condition) throw new Error(message);
}
function triggersFor(handler) {
  return triggers.filter(function (trigger) { return trigger.handler === handler; });
}

triggerTdccWeeklyReport();
requireBehavior(triggers.length === 1, "Saturday start must create exactly one temporary trigger");
requireBehavior(
  triggersFor("orchestrateTdccIndividualRefresh").length === 1 &&
    triggers[0].everyMinutes === 5,
  "active TDCC work must use the five-minute poller"
);

let state = readTdccChainState_();
scheduleTdccDataRetry_(state, {
  id: "200",
  html_url: "https://example.invalid/200",
  conclusion: "failure",
});
state = readTdccChainState_();
requireBehavior(triggers.length === 1, "data wait must replace the active poller");
requireBehavior(
  triggersFor("resumeTdccIndividualRefreshRetry").length === 1 &&
    triggers[0].at instanceof Date &&
    !Object.prototype.hasOwnProperty.call(triggers[0], "everyMinutes"),
  "official-data wait must use one one-time retry trigger"
);
const retryDelayMs = new Date(state.next_retry_at).getTime() - Date.now();
requireBehavior(
  retryDelayMs > 29 * 60 * 1000 && retryDelayMs <= 30 * 60 * 1000,
  "official-data retry must be approximately 30 minutes"
);

state.next_retry_at = new Date(Date.now() - 1000).toISOString();
writeTdccChainState_(state);
dispatchScheduledTdccRetry_(state);
requireBehavior(triggers.length === 1, "retry dispatch must leave one active poller");
requireBehavior(
  triggersFor("orchestrateTdccIndividualRefresh").length === 1 &&
    triggers[0].everyMinutes === 5,
  "retry dispatch must restore five-minute active polling"
);

try {
  failTdccChain_(state, "tdcc_failed", "simulated terminal failure");
} catch (error) {
  requireBehavior(error.message === "simulated terminal failure", "terminal error must propagate");
}
requireBehavior(triggers.length === 0, "terminal failure must remove all temporary triggers");

installTdccActivePollTrigger_();
state.phase = "complete";
delete state.error;
writeTdccChainState_(state);
orchestrateTdccIndividualRefresh();
requireBehavior(triggers.length === 0, "completed state must remove all temporary triggers");

triggerBuilder("triggerEveningDataOnlyRepair")
  .timeBased()
  .everyDays(1)
  .atHour(1)
  .nearMinute(5)
  .inTimezone("UTC")
  .create();
triggerBuilder("triggerEveningDataOnlyRepair")
  .timeBased()
  .everyDays(1)
  .atHour(2)
  .nearMinute(10)
  .inTimezone("UTC")
  .create();
requireBehavior(
  triggersFor("triggerEveningDataOnlyRepair").length === 2,
  "lifecycle fixture must start with two stale evening repair triggers"
);
triggerBuilder("triggerDailyPriceGapRepair")
  .timeBased()
  .everyDays(1)
  .atHour(10)
  .nearMinute(30)
  .inTimezone("Asia/Taipei")
  .create();
triggerBuilder("triggerDailyPriceGapRepair")
  .timeBased()
  .everyDays(1)
  .atHour(10)
  .nearMinute(30)
  .inTimezone("Asia/Taipei")
  .create();
requireBehavior(
  triggersFor("triggerDailyPriceGapRepair").length === 2,
  "lifecycle fixture must start with two stale retired morning repair triggers"
);

installAllWorkflowTriggers();
requireBehavior(
  triggersFor("orchestrateTdccIndividualRefresh").length === 0 &&
    triggersFor("resumeTdccIndividualRefreshRetry").length === 0,
  "recurring trigger installation must not create an idle TDCC poller"
);
const safety = triggersFor("triggerIndividualStockDataRefresh");
requireBehavior(
  safety.length === 1 && safety[0].atHour === 22 && safety[0].nearMinute === 20,
  "daily 22:20 individual refresh safety trigger must remain installed"
);
const eveningRepair = triggersFor("triggerEveningDataOnlyRepair");
requireBehavior(
  triggersFor("triggerDailyPriceGapRepair").length === 0,
  "standard rebuild must remove every retired 10:30 daily price-gap trigger"
);
requireBehavior(
  eveningRepair.length === 1 &&
    eveningRepair[0].everyDays === 1 &&
    eveningRepair[0].atHour === 20 &&
    eveningRepair[0].nearMinute === 30 &&
    eveningRepair[0].timezone === "Asia/Taipei",
  "standard rebuild must replace stale copies with one daily 20:30 Asia/Taipei evening repair trigger"
);
installAllWorkflowTriggers();
const eveningRepairAfterSecondInstall = triggersFor("triggerEveningDataOnlyRepair");
requireBehavior(
  triggersFor("triggerDailyPriceGapRepair").length === 0,
  "repeated standard rebuild must not recreate the retired morning repair trigger"
);
requireBehavior(
  eveningRepairAfterSecondInstall.length === 1 &&
    eveningRepairAfterSecondInstall[0].everyDays === 1 &&
    eveningRepairAfterSecondInstall[0].atHour === 20 &&
    eveningRepairAfterSecondInstall[0].nearMinute === 30 &&
    eveningRepairAfterSecondInstall[0].timezone === "Asia/Taipei",
  "repeated standard rebuild must remain idempotent with exactly one evening repair trigger"
);
process.stdout.write("trigger-lifecycle-pass");
'''
    script = tmp_path / "apps_script_trigger_lifecycle.js"
    script.write_text(source + "\n" + harness, encoding="utf-8")
    result = subprocess.run(
        [node, str(script)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout == "trigger-lifecycle-pass"


def test_apps_script_tdcc_chain_uses_only_event_scoped_temporary_triggers() -> None:
    trigger_body = validate_apps_script_workflow_triggers.apps_script_function_body(
        "triggerTdccWeeklyReport"
    )
    orchestrator_body = validate_apps_script_workflow_triggers.apps_script_function_body(
        "orchestrateTdccIndividualRefresh"
    )
    retry_scheduler_body = validate_apps_script_workflow_triggers.apps_script_function_body(
        "scheduleTdccDataRetry_"
    )
    retry_dispatch_body = validate_apps_script_workflow_triggers.apps_script_function_body(
        "dispatchScheduledTdccRetry_"
    )
    failure_body = validate_apps_script_workflow_triggers.apps_script_function_body(
        "failTdccChain_"
    )

    assert "installTdccActivePollTrigger_();" in trigger_body
    assert "installTdccDataRetryTrigger_(state.next_retry_at);" in retry_scheduler_body
    assert "installTdccActivePollTrigger_();" in retry_dispatch_body
    assert orchestrator_body.count("removeTdccIndividualRefreshOrchestratorTriggers_();") >= 3
    assert "recordTdccDispatch_(state);" in failure_body
    assert "removeTdccIndividualRefreshOrchestratorTriggers_();" in failure_body


def test_individual_refresh_workflow_commits_unique_run_status_evidence() -> None:
    workflow_text = (
        ROOT / ".github" / "workflows" / "individual_stock_data_refresh.yml"
    ).read_text(encoding="utf-8")

    assert "Write individual stock refresh run status" in workflow_text
    assert "python scripts/validate_apps_script_workflow_triggers.py" in workflow_text
    assert 'os.environ["GITHUB_RUN_ID"]' in workflow_text
    assert 'os.environ["GITHUB_SHA"]' in workflow_text
    assert '"official_signal_date": signal_date' in workflow_text
    assert '"source_tdcc_dataset_id": dataset_id' in workflow_text
    assert 'expected_date_source = "report_ready_csv_signal_date"' in workflow_text
    assert "python scripts/validate_tdcc_dataset_manifest.py" in workflow_text
    assert "tdcc_dataset_manifest_latest.json" in workflow_text
    assert "individual_stock_refresh_run_status_latest.json" in workflow_text
    assert "git add output/latest/individual_stock_reports/" in workflow_text
    assert "git add docs/latest/individual_stock_reports/" in workflow_text
    assert workflow_text.index("Build individual stock packets and windows") < workflow_text.index(
        "Write individual stock refresh run status"
    )
    assert workflow_text.index("Write individual stock refresh run status") < workflow_text.index(
        "Commit individual stock refresh outputs"
    )


def test_tdcc_and_individual_workflows_remain_external_dispatch_only() -> None:
    forbidden = [
        "workflow_run:",
        "repository_dispatch:",
        "gh workflow run",
        "api.github.com",
        "/dispatches",
    ]
    for workflow_file in ["tdcc_weekly.yml", "individual_stock_data_refresh.yml"]:
        text = (ROOT / ".github" / "workflows" / workflow_file).read_text(
            encoding="utf-8"
        )
        assert "on:\n  workflow_dispatch:" in text
        for pattern in forbidden:
            assert pattern not in text


def test_canonical_chatgpt_side_generator_is_tracked_and_not_legacy_six_category() -> None:
    entrypoint = ROOT / "scripts" / "run_chatgpt_daily_report_entrypoint.py"
    entrypoint_text = entrypoint.read_text(encoding="utf-8", errors="replace")
    path = ROOT / "scripts" / "generate_chatgpt_side_daily_reports.py"
    text = path.read_text(encoding="utf-8", errors="replace")

    assert entrypoint.exists()
    assert "resolve_daily_report_source_state" in entrypoint_text
    assert "create_registered_full_temp_worktree" in entrypoint_text
    assert 'consumer_id="chatgpt_daily_report_entrypoint"' in entrypoint_text
    assert "CHATGPT_DAILY_REPORT_ENTRYPOINT" in entrypoint_text
    assert "CHATGPT_DAILY_SOURCE_REF" in entrypoint_text
    assert "PYTHONIOENCODING" in entrypoint_text
    assert "reconfigure(encoding=\"utf-8\", errors=\"replace\")" in entrypoint_text
    assert "source-gate-only" in entrypoint_text
    assert path.exists()
    assert "CATEGORY_SPECS" not in text
    assert 'REPO = ROOT / "tdcc-weekly-report-git"' not in text
    assert "daily_report_model_registry_latest.csv" in text
    assert "CHATGPT_DAILY_SOURCE_REF" in text
    assert "daily_candidate_model_signals_for_report_latest.csv" in text
    assert "model_score" in text
    assert "risk_tags" in text
    for field in DAILY_DECISION_LAYER_FIELDS:
        assert field not in text
    assert "mainstream_curated_recommendation_rows" in text
    assert "non_mainstream_curated_recommendation_rows" in text
    assert "資金進入族群觀察" in text
    assert "daily_candidate_group_rotation_latest.csv" in text
    assert "CHATGPT_SIDE_KLINE_DAYS = 126" in text
    assert ".tail(CHATGPT_SIDE_KLINE_DAYS)" in text
    assert "kline_180" not in text
    assert "tail(180)" not in text
    assert "180日K線" not in text
    assert "resolve_daily_report_source_state" in text
    assert "require_entrypoint_invocation" in text
    assert "run_chatgpt_daily_report_entrypoint.py" in text
    assert "--request-date" not in text
    assert "args.request_date" not in text
    assert "fetch_remote_readme_values" not in text
    assert "REMOTE_README_URLS" not in text
    assert 'REQUEST_DATE = datetime.now().strftime("%Y%m%d")' not in text

    resolver = ROOT / "scripts" / "resolve_daily_report_source_state.py"
    resolver_text = resolver.read_text(encoding="utf-8", errors="replace")
    assert resolver.exists()
    assert "origin/main" in resolver_text
    assert "git show" in resolver_text
    assert "data_freshness_latest.csv" in resolver_text
    assert "READ_ME_FIRST_DAILY_REPORT.txt" in resolver_text
    assert "chatgpt_daily_report_packet_latest.txt" in resolver_text
    assert "OneDrive" in resolver_text

    gitignore = (ROOT / ".gitignore").read_text(encoding="utf-8", errors="replace")
    assert "chatgpt_side_outputs*/" in gitignore


def test_observation_list_is_row_per_stock_not_joined_cell() -> None:
    path = ROOT / "scripts" / "generate_chatgpt_side_daily_reports.py"
    text = path.read_text(encoding="utf-8", errors="replace")
    start = text.index("def mainstream_curated_front_observation_rows(")
    end = text.index("\ndef non_mainstream_curated_front_observation_rows(", start)
    function_text = text[start:end]

    assert 'rows = [["榜別", "模型", "股票", "模型狀態", "分數 / 風險"]]' in function_text
    assert "listing_status_label(row, stage)" in function_text
    assert "listing_status_sort_key(listing_label)" in function_text
    assert '"新上榜": 0' in text
    assert '"重複上榜": 1' in text
    assert "model_rows += 1" in function_text
    assert '".join(lines)' not in function_text

    non_mainstream_pdf = text[
        text.index("def build_non_mainstream_curated_pdf(") : text.index(
            "\ndef build_mainstream_full_candidate_pdf(",
            text.index("def build_non_mainstream_curated_pdf("),
        )
    ]
    assert "non_mainstream_curated_front_observation_rows(" not in non_mainstream_pdf
    assert "non_mainstream_curated_recommendation_rows(" not in non_mainstream_pdf


def test_daily_pdf_packet_and_rules_do_not_depend_on_decision_layer() -> None:
    paths = [
        ROOT / "scripts" / "generate_chatgpt_side_daily_reports.py",
        ROOT / "build_chatgpt_daily_report_packet.py",
        ROOT / "build_daily_market_report_artifacts.py",
        ROOT / "build_chatgpt_daily_report_rules.py",
        ROOT / "scripts" / "build_chatgpt_indicator_usage_guide.py",
        ROOT / "scripts" / "build_volume_breakout_watch.py",
        ROOT / "rules" / "daily_stock_candidate_rules.md",
        ROOT / "docs" / "rules" / "daily_stock_candidate_rules.md",
    ]

    for path in paths:
        text = path.read_text(encoding="utf-8", errors="replace")
        for field in DAILY_DECISION_LAYER_FIELDS:
            assert field not in text, f"{path.name} still references {field}"
        for phrase in DAILY_OPERATION_CONCLUSION_PHRASES:
            assert phrase not in text, f"{path.name} still emits {phrase}"

    packet_text = (ROOT / "build_chatgpt_daily_report_packet.py").read_text(
        encoding="utf-8"
    )
    assert "daily_candidate_model_signals_for_report_latest.csv" in packet_text
    assert "model_score" in packet_text
    assert "risk_penalty_tags" in packet_text


def test_daily_market_report_consumes_advisory_volume_watch_rank() -> None:
    source = (ROOT / "build_daily_market_report_artifacts.py").read_text(
        encoding="utf-8"
    )
    volume_columns = source.split("volume_cols = [", 1)[1].split("]", 1)[0]

    assert '"advisory_volume_breakout_rank"' in volume_columns
    assert '"volume_breakout_rank"' not in volume_columns


def test_daily_production_sources_do_not_build_or_depend_on_decision_layer() -> None:
    workflow = (ROOT / ".github" / "workflows" / "daily_full_pipeline.yml").read_text(
        encoding="utf-8",
        errors="replace",
    )
    assert "build_daily_candidate_decision_layer.py" not in workflow
    assert "validate_daily_candidate_decision_layer.py" not in workflow

    assert not (ROOT / "scripts" / "build_daily_candidate_decision_layer.py").exists()
    assert not (ROOT / "scripts" / "validate_daily_candidate_decision_layer.py").exists()

    paths = [
        ROOT / "scripts" / "build_daily_candidate_model_layer.py",
        ROOT / "scripts" / "build_daily_theme_leadership_layer.py",
        ROOT / "scripts" / "validate_daily_theme_leadership_layer.py",
        ROOT / "scripts" / "build_non_revenue_momentum_watch.py",
        ROOT / "scripts" / "build_theme_event_watch.py",
        ROOT / "scripts" / "update_daily_theme_status_history.py",
        ROOT / "scripts" / "check_raw_data_health.py",
        ROOT / "publish_chatgpt_report_readme_and_check.py",
    ]

    for path in paths:
        text = path.read_text(encoding="utf-8", errors="replace")
        if path.name == "build_daily_theme_leadership_layer.py":
            start = text.index("DEPRECATED_DECISION_COLUMNS = [")
            end = text.index("\n\nBULLISH_WARRANT_SIGNALS", start)
            cleanup_block = text[start:end]
            for field in DAILY_DECISION_LAYER_FIELDS:
                if field != "daily_candidate_decision":
                    assert field in cleanup_block
            text = text[:start] + text[end:]
        for field in DAILY_DECISION_LAYER_FIELDS:
            assert field not in text, f"{path.as_posix()} still references {field}"


def test_formal_daily_report_dates_use_freshness_hard_gate_without_fallbacks() -> None:
    tracking_text = (ROOT / "scripts" / "tracking_utils.py").read_text(encoding="utf-8")
    start = tracking_text.index("def require_daily_report_ready_main_price_date(")
    end = tracking_text.index("\n\ndef load_price_history(", start)
    hard_gate_body = tracking_text[start:end]

    for field in ["main_price_date", "report_ready", "warrant_ready", "daily_pdf_ready"]:
        assert field in hard_gate_body
    assert "latest_stock_price_history_date" not in hard_gate_body
    assert "latest_price_date" not in hard_gate_body

    files = {
        ROOT / "build_daily_market_report_artifacts.py": [
            "require_daily_report_ready_main_price_date",
        ],
        ROOT / "scripts" / "build_theme_event_watch.py": [
            "main_price_date_from_freshness",
        ],
    }
    for path, required in files.items():
        text = path.read_text(encoding="utf-8")
        for literal in required:
            assert literal in text, f"{path.as_posix()} missing {literal}"

    forbidden = {
        ROOT / "build_daily_market_report_artifacts.py": [
            'dates = candidates["date"].map(normalize_date)',
            "all_candidates_latest.csv date 最大值",
            'datetime.now(ZoneInfo("Asia/Taipei")).strftime("%Y%m%d")',
        ],
        ROOT / "scripts" / "build_theme_event_watch.py": [
            'return datetime.now().strftime("%Y%m%d")',
            "or datetime.now()",
        ],
        ROOT / "build_warrant_flow_latest.py": [
            'datetime.now(ZoneInfo("Asia/Taipei")).strftime("%Y%m%d")',
        ],
    }
    for path, literals in forbidden.items():
        text = path.read_text(encoding="utf-8")
        for literal in literals:
            assert literal not in text, f"{path.as_posix()} still has date fallback {literal}"


def test_daily_workflow_uses_latest_only_volume_breakout_watch() -> None:
    text = (ROOT / ".github" / "workflows" / "daily_full_pipeline.yml").read_text(
        encoding="utf-8"
    )

    assert "python scripts/build_volume_breakout_watch.py --latest-only" in text
    assert "python scripts/build_volume_breakout_watch.py\n" not in text
    assert text.count("python scripts/validate_daily_staged_paths.py") == 3
    assert "git add docs/latest/ || true" not in text
    assert "git add output/latest/ docs/latest/ || true" not in text


def test_daily_workflow_stages_complete_mirror_registry_before_first_commit_validation() -> None:
    text = (ROOT / ".github" / "workflows" / "daily_full_pipeline.yml").read_text(
        encoding="utf-8"
    )
    commit_block = text[
        text.index("- name: Commit report artifacts, packets, and rules first") :
        text.index("- name: Wait briefly for GitHub Pages and raw propagation")
    ]

    stage_command = "python scripts/stage_daily_latest_mirrors.py"
    validate_command = "python scripts/validate_daily_staged_paths.py"
    assert commit_block.count(stage_command) == 1
    assert commit_block.index(stage_command) < commit_block.index(validate_command)


def test_complete_mirror_registry_stager_repairs_the_production_index_failure(
    tmp_path,
    monkeypatch,
) -> None:
    output_dir = tmp_path / "output" / "latest"
    docs_dir = tmp_path / "docs" / "latest"
    output_dir.mkdir(parents=True)
    docs_dir.mkdir(parents=True)
    mirror_names = validate_daily_staged_paths.registered_mirror_files()

    subprocess.run(["git", "init"], cwd=tmp_path, check=True, capture_output=True)
    subprocess.run(
        ["git", "config", "user.name", "mirror-registry-test"],
        cwd=tmp_path,
        check=True,
    )
    subprocess.run(
        ["git", "config", "user.email", "mirror-registry-test@example.invalid"],
        cwd=tmp_path,
        check=True,
    )
    for index, name in enumerate(mirror_names):
        content = f"old-{index}\n".encode()
        (output_dir / name).write_bytes(content)
        (docs_dir / name).write_bytes(content)
    subprocess.run(
        ["git", "add", "--", "output/latest", "docs/latest"],
        cwd=tmp_path,
        check=True,
    )
    subprocess.run(
        ["git", "commit", "-m", "baseline"],
        cwd=tmp_path,
        check=True,
        capture_output=True,
    )

    for index, name in enumerate(mirror_names):
        content = f"new-{index}\n".encode()
        (output_dir / name).write_bytes(content)
        (docs_dir / name).write_bytes(content)
    subprocess.run(["git", "add", "--", "output/latest"], cwd=tmp_path, check=True)
    non_indicator_docs = [
        f"docs/latest/{name}"
        for name in mirror_names
        if name not in validate_daily_staged_paths.INDICATOR_GUIDE_MIRROR_FILES
    ]
    subprocess.run(["git", "add", "--", *non_indicator_docs], cwd=tmp_path, check=True)

    monkeypatch.setattr(validate_daily_staged_paths, "ROOT", tmp_path)
    monkeypatch.setattr(validate_daily_staged_paths, "LATEST_DIR", output_dir)
    monkeypatch.setattr(validate_daily_staged_paths, "DOCS_LATEST_DIR", docs_dir)
    monkeypatch.setattr(stage_daily_latest_mirrors, "ROOT", tmp_path)
    monkeypatch.setattr(stage_daily_latest_mirrors, "LATEST_DIR", output_dir)
    monkeypatch.setattr(stage_daily_latest_mirrors, "DOCS_LATEST_DIR", docs_dir)

    errors_before = validate_daily_staged_paths.validate_docs_latest_mirrors()
    assert errors_before == [
        "git index docs/latest mirror differs from git index output/latest: "
        f"docs/latest/{name}"
        for name in validate_daily_staged_paths.INDICATOR_GUIDE_MIRROR_FILES
    ]

    assert stage_daily_latest_mirrors.main() == 0
    assert validate_daily_staged_paths.validate_docs_latest_mirrors() == []
    staged = subprocess.run(
        ["git", "diff", "--cached", "--name-only"],
        cwd=tmp_path,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.splitlines()
    expected = {
        path
        for name in mirror_names
        for path in (f"output/latest/{name}", f"docs/latest/{name}")
    }
    assert set(staged) == expected


def test_complete_mirror_registry_stager_rejects_a_missing_pair(
    tmp_path,
    monkeypatch,
) -> None:
    output_dir = tmp_path / "output" / "latest"
    docs_dir = tmp_path / "docs" / "latest"
    output_dir.mkdir(parents=True)
    docs_dir.mkdir(parents=True)
    missing_name = validate_daily_staged_paths.registered_mirror_files()[0]

    monkeypatch.setattr(stage_daily_latest_mirrors, "ROOT", tmp_path)
    monkeypatch.setattr(stage_daily_latest_mirrors, "LATEST_DIR", output_dir)
    monkeypatch.setattr(stage_daily_latest_mirrors, "DOCS_LATEST_DIR", docs_dir)
    monkeypatch.setattr(
        stage_daily_latest_mirrors,
        "registered_mirror_files",
        lambda: (missing_name,),
    )

    paths, errors = stage_daily_latest_mirrors.collect_mirror_paths()
    assert paths == []
    assert errors == [f"missing registered mirror pair: output/latest/{missing_name}"]


def test_closed_market_dependencies_precede_evidence_publication() -> None:
    import yaml

    workflow = yaml.safe_load(boundaries.DAILY_WORKFLOW.read_text(encoding="utf-8"))
    job = workflow["jobs"]["record-market-closure"]
    steps = job["steps"]
    names = [step["name"] for step in steps]
    setup_index = names.index("Set up Python")
    install_index = names.index("Install closed-market evidence dependencies")
    publish_index = names.index("Commit closed market evidence only")
    assert setup_index < install_index < publish_index
    setup = steps[setup_index]
    assert setup["uses"] == "actions/setup-python@v6"
    assert setup["with"]["python-version"] == "3.11"
    assert steps[install_index]["run"].strip() == (
        "python -m pip install --disable-pip-version-check pandas"
    )
    assert "python build_data_freshness_latest.py" in steps[publish_index]["run"]
    assert not job.get("continue-on-error", False)
    for index in (setup_index, install_index, publish_index):
        assert "if" not in steps[index]
        assert not steps[index].get("continue-on-error", False)


def test_daily_workflow_market_session_gate_is_main_only_and_fail_closed() -> None:
    text = (ROOT / ".github" / "workflows" / "daily_full_pipeline.yml").read_text(
        encoding="utf-8"
    )

    assert "market-session-preflight:" in text
    assert "Reject non-main production dispatch" in text
    assert "github.ref_name != 'main'" in text
    assert "python scripts/market_session_calendar.py --phase preflight" in text
    assert "record-market-closure:" in text
    assert (
        "if: github.run_attempt == 1 && "
        "needs.market-session-preflight.outputs.should_run_daily_pipeline == 'true'"
    ) in text
    assert (
        "OFFICIAL_PRICE_TARGET_DATE: "
        "${{ needs.market-session-preflight.outputs.expected_main_price_date }}"
    ) in text
    assert "Verify open-confirmed target date" in text

    preflight_start = text.index("  market-session-preflight:")
    closure_start = text.index("  record-market-closure:")
    source_gate_start = text.index("  daily-pdf-source-gate-validation:")
    preflight_block = text[preflight_start:closure_start]
    closure_block = text[closure_start:source_gate_start]

    for forbidden in ("git commit", "git push", "pages.yml"):
        assert forbidden not in preflight_block
    for forbidden in (
        "fetch_official_daily_price.py",
        "git add data/daily_price/",
        "generate_chatgpt_side_daily_reports.py",
        "validate_chatgpt_daily_report_new_conversation_replay.py",
        "pages.yml",
    ):
        assert forbidden not in closure_block
    assert "python build_data_freshness_latest.py" in closure_block
    assert "python scripts/daily_authority_release.py publish" in closure_block
    assert "python scripts/daily_authority_release.py validate-staged" in closure_block

    source_gate_block = boundaries.workflow_job_block(
        text,
        "daily-pdf-source-gate-validation",
    )
    assert boundaries.workflow_job_block(text, "daily-pdf-dfkai-replay") == ""
    assert "chatgpt_side_outputs_new_conversation_replay" not in text

    assert "runs-on: ubuntu-latest" in source_gate_block
    assert "inputs.validate_latest_daily_pdf_replay == true" in source_gate_block
    assert "needs.record-market-closure.result == 'success'" in source_gate_block
    assert "needs.market-session-preflight.outputs.market_status == 'closed_scheduled'" in source_gate_block
    assert "--source-gate-only" in source_gate_block
    assert '--validation-replay-main-price-date "$EXPECTED_MAIN_PRICE_DATE"' in source_gate_block
    assert 'source_gate_log="$RUNNER_TEMP/daily_pdf_source_gate_validation.log"' in source_gate_block
    assert 'tee "$source_gate_log"' in source_gate_block
    assert "path: ${{ runner.temp }}/daily_pdf_source_gate_validation.log" in source_gate_block
    assert "tee daily_pdf_source_gate_validation.log" not in source_gate_block
    assert "path: daily_pdf_source_gate_validation.log" not in source_gate_block
    assert "Install and validate DFKai-SB" not in source_gate_block
    assert "validate_chatgpt_daily_report_new_conversation_replay.py" not in source_gate_block
    assert "*.pdf" not in source_gate_block
    assert "closed_emergency" not in source_gate_block
    for forbidden in ("git commit", "git push", "pages.yml"):
        assert forbidden not in source_gate_block


def test_recent_price_gap_workflow_bundles_zero_repair_without_publishing_market_session() -> None:
    text = (ROOT / ".github" / "workflows" / "repair_recent_daily_price_gaps.yml").read_text(
        encoding="utf-8"
    )

    assert "Reject non-main production dispatch" in text
    assert "github.ref_name != 'main'" in text
    assert "ref: ${{ github.sha }}" in text
    assert "ref: ${{ needs.repair-recent-daily-price-gaps.outputs.source_bundle_commit_sha }}" in text
    assert "Validate workflow automation boundaries" not in text
    assert not any(
        line.strip().lower().startswith("if:") and "REPAIR_ACTION_COUNT" in line
        for line in text.splitlines()
    )
    assert "Build immutable current-day source recovery bundle" in text
    assert "resume-daily-full-from-source-bundle:" in text
    assert "MARKET_SESSION_CHANGE_COUNT" not in text
    assert "git add output/latest/market_session_status_latest.json" not in text
    assert "git add data/market_calendar/exceptional_non_trading_days.csv" not in text
    assert "bash scripts/ci_push_with_retry.sh main 5" not in text
    assert "git push origin HEAD:main" in text
    assert "for push_attempt in 1 2 3" in text
    assert text.count("for push_attempt in 1 2 3; do") == 2
    assert text.count("for fetch_attempt in 1 2 3; do") == 2
    assert "moving main overlaps staged repair source-bundle paths" in text
    assert 'git merge --no-edit "$remote_main_sha"' in text
    exact_continuity = (
        'python scripts/validate_daily_price_history_continuity.py '
        '--main-price-date "$REPAIR_TARGET_DATE"'
    )
    assert exact_continuity in text
    for identity_arg in (
        '--target-date "$REPAIR_TARGET_DATE"',
        '--source-base-sha "$REPAIR_BASE_SHA"',
        '--manifest-path "${{ steps.source_bundle.outputs.manifest_path }}"',
        '--manifest-sha256 "${{ steps.source_bundle.outputs.manifest_sha256 }}"',
        '--source-bundle-sha "${{ steps.source_bundle.outputs.source_bundle_sha }}"',
    ):
        assert identity_arg in text
    assert text.index("Summarize recent repair result") < text.index(
        exact_continuity
    ) < text.index("Build immutable current-day source recovery bundle") < text.index(
        "python scripts/validate_recent_daily_price_repair_staged_paths.py"
    ) < text.index('git commit -m "Persist ${REPAIR_TARGET_DATE} daily source recovery bundle"')


def test_recent_price_gap_boundary_rejects_zero_repair_commit_guard() -> None:
    text = (ROOT / ".github" / "workflows" / "repair_recent_daily_price_gaps.yml").read_text(
        encoding="utf-8"
    )
    assert boundaries.validate_recent_price_gap_workflow_contract(text) == []

    for guard in (
        "        if: env.REPAIR_ACTION_COUNT != '0'\n",
        "        if: ${{ env.REPAIR_ACTION_COUNT != '0' }}\n",
        "        if: >-\n"
        "          ${{ env.REPAIR_ACTION_COUNT != '0' }}\n",
        "        if: >- # folded condition\n"
        "          ${{ env.REPAIR_ACTION_COUNT != '0' }}\n",
    ):
        guarded = text.replace(
            "      - name: Commit repaired recent daily price gaps\n",
            "      - name: Commit repaired recent daily price gaps\n" + guard,
            1,
        )
        errors = boundaries.validate_recent_price_gap_workflow_contract(guarded)
        assert any("even when repair action count is zero" in error for error in errors)


def test_recent_price_gap_boundary_requires_immutable_bundle_resume() -> None:
    text = (ROOT / ".github" / "workflows" / "repair_recent_daily_price_gaps.yml").read_text(
        encoding="utf-8"
    )
    missing_bundle = text.replace(
        "Build immutable current-day source recovery bundle",
        "Build disabled source recovery bundle",
        1,
    )
    errors = boundaries.validate_recent_price_gap_workflow_contract(missing_bundle)
    assert any("must build an immutable current-day source bundle" in error for error in errors)


def test_only_daily_full_pipeline_can_stage_authoritative_latest_surfaces() -> None:
    workflows = ROOT / ".github" / "workflows"
    for path in workflows.glob("*.yml"):
        if path.name == "daily_full_pipeline.yml":
            continue
        text = path.read_text(encoding="utf-8")
        assert "scripts/daily_authority_release.py publish" not in text, path.name
        normalized = text.replace("\\\n", " ")
        for line in normalized.splitlines():
            command = line.strip()
            if command.startswith("git add"):
                if (
                    path == boundaries.HISTORICAL_SOURCE_REPLAY_WORKFLOW
                    and command == boundaries.HISTORICAL_REPLAY_FRESHNESS_STAGE_COMMAND
                ):
                    continue
                assert not boundaries.git_add_command_covers_authority(command), (path.name, command)
    daily = (workflows / "daily_full_pipeline.yml").read_text(encoding="utf-8")
    assert "output/latest/market_session_status_latest.json" in daily
    assert "output/latest/data_freshness_latest.csv" in daily
    assert daily.count("python scripts/daily_authority_release.py publish") == 2
    assert daily.count("python scripts/daily_authority_release.py validate-staged") == 2
    assert "ci_push_with_retry.sh" not in daily
    assert "git pull --rebase" not in daily
    assert 'git commit -m "Update daily report artifacts and packets" ||' not in daily
    assert 'git push origin "HEAD:refs/heads/main"' in daily
    assert 'git push origin "HEAD:$TARGET_BRANCH"' in daily


@pytest.mark.parametrize(
    "command",
    (
        "git add output/latest/",
        "git add output/",
        "git add -A",
        "git add --all -- .",
        "git add -u",
        "git add output/latest/*.json",
        "git add output/latest/data_freshness_latest.*",
        "git add output/latest/.",
        "git add ':(glob)output/latest/*.json'",
        "git add output/latest/$artifact",
        "command git add output/latest/",
        "env RELEASE=1 git add output/latest/",
        "bash -c 'git add output/latest/'",
        "bash -lc 'git add output/latest/'",
        "/bin/bash -c 'git add output/latest/data_freshness_latest.csv'",
        "if true; then git add output/latest/data_freshness_latest.md; fi",
        "git -c core.autocrlf=false add output/latest/market_session_status_latest.json",
        "git stage output/latest/data_freshness_latest.csv",
        "git -C . add output/latest/",
        "git add --pathspec-from-file=paths.txt",
    ),
)
def test_non_daily_workflow_broad_staging_cannot_bypass_authority_ownership(command: str) -> None:
    assert boundaries.git_add_command_covers_authority(command)


def test_no_replace_objects_remote_add_is_not_mistaken_for_authority_staging() -> None:
    assert not boundaries.git_add_command_covers_authority(
        'git --no-replace-objects remote add origin "$REPOSITORY_URL"'
    )
    assert boundaries.git_add_command_covers_authority(
        "git --no-replace-objects add output/latest/"
    )


@pytest.mark.parametrize(
    "command",
    (
        "git commit -am update",
        "command git commit --all -m update",
        "git commit --only output/latest/data_freshness_latest.csv",
        "git commit -m update -- output/latest/",
        "env RELEASE=1 git commit output/latest/market_session_status_latest.json",
        "bash -c 'git commit --only output/latest/data_freshness_latest.md'",
        "bash -lc 'git commit --only output/latest/data_freshness_latest.md'",
        "if true; then git commit --only output/latest/data_freshness_latest.csv; fi",
        "git commit --pathspec-from-file=paths.txt -m update",
    ),
)
def test_non_daily_workflow_commit_all_cannot_bypass_authority_ownership(command: str) -> None:
    assert boundaries.git_commit_command_covers_authority(command)


@pytest.mark.parametrize(
    "command",
    (
        "git update-index --add output/latest/data_freshness_latest.csv",
        "if true; then git update-index --add output/latest/market_session_status_latest.json; fi",
    ),
)
def test_non_daily_workflow_update_index_cannot_bypass_authority_ownership(command: str) -> None:
    assert boundaries.git_update_index_command_may_stage(command)


@pytest.mark.parametrize(
    "command",
    (
        "git rm output/latest/data_freshness_latest.csv",
        "git mv output/latest/data_freshness_latest.md moved.md",
        "git apply --cached authority.patch",
        "git apply --index authority.patch",
        "if true; then git apply --cached authority.patch; fi",
        "git read-tree replacement-tree",
        "git reset replacement-tree -- output/latest/data_freshness_latest.csv",
        "git checkout replacement-tree -- output/latest/market_session_status_latest.json",
        "git restore --staged --source=replacement-tree output/latest/data_freshness_latest.md",
        "git restore -S -s replacement-tree output/latest/data_freshness_latest.md",
        "git stash apply --index",
        "git merge other-branch",
        "git cherry-pick deadbeef",
        "git commit-tree replacement-tree",
        "git update-ref refs/heads/main deadbeef",
    ),
)
def test_non_daily_native_git_mutation_cannot_bypass_authority_ownership(command: str) -> None:
    assert boundaries.git_native_mutation_may_publish_authority(command)


def test_daily_model_scope_avoids_update_ref_without_weakening_native_git_boundary() -> None:
    text = boundaries.DAILY_MODEL_MAINTENANCE_PR_WORKFLOW.read_text(encoding="utf-8")
    scope_block = boundaries.workflow_job_block(text, "scope")

    assert "update-ref" not in scope_block
    assert "rev-parse HEAD" not in scope_block
    assert boundaries.git_native_mutation_may_publish_authority(
        'git --no-replace-objects update-ref --no-deref HEAD "$MERGE_SHA"'
    )


def test_daily_model_scope_contract_requires_all_pr_and_stable_aggregate() -> None:
    text = boundaries.DAILY_MODEL_MAINTENANCE_PR_WORKFLOW.read_text(encoding="utf-8")

    assert boundaries.validate_daily_model_pr_scope_contract(text) == []

    filtered = text.replace(
        "  pull_request:\n",
        '  pull_request:\n    paths:\n      - "scripts/**"\n',
        1,
    )
    assert any(
        "must remain all-PR" in error
        for error in boundaries.validate_daily_model_pr_scope_contract(filtered)
    )

    missing_aggregate = text.replace(
        "  daily-model-maintenance-pr-validation:",
        "  renamed-daily-model-aggregate:",
        1,
    )
    assert any(
        "missing stable aggregate job" in error
        for error in boundaries.validate_daily_model_pr_scope_contract(missing_aggregate)
    )


@pytest.mark.parametrize(
    ("needle", "replacement"),
    (
        (
            "effective_base_sha: ${{ steps.scope.outputs.effective_base_sha }}",
            "effective_base_sha: ${{ github.event.pull_request.base.sha }}",
        ),
        ('effective_base_sha="origin/main"', 'effective_base_sha=""'),
        (
            'git --no-replace-objects rev-list --parents -n 1 "$MERGE_SHA"',
            'git --no-replace-objects rev-list -n 1 "$MERGE_SHA"',
        ),
        (
            'read -r observed_merge observed_base observed_head unexpected_parent <<< "$merge_identity"',
            'read -r observed_merge observed_base observed_head <<< "$merge_identity"',
        ),
        (
            '[ -n "${unexpected_parent:-}" ]',
            '[ -z "${unexpected_parent:-}" ]',
        ),
        (
            '[ "$observed_merge" != "$MERGE_SHA" ]',
            '[ "$observed_base" != "$MERGE_SHA" ]',
        ),
        (
            '[ "$observed_head" != "$HEAD_SHA" ]',
            '[ "$observed_base" != "$HEAD_SHA" ]',
        ),
        (
            'effective_base_sha="$observed_base"',
            'effective_base_sha="$HEAD_SHA"',
        ),
        (
            '--base-sha "$effective_base_sha"',
            '--base-sha "${{ github.event.pull_request.base.sha }}"',
        ),
        (
            "BASE_SHA: ${{ needs.scope.outputs.effective_base_sha }}",
            "BASE_SHA: ${{ github.event.pull_request.base.sha || 'origin/main' }}",
        ),
        (
            "printf 'effective_base_sha=%s\\n' \"$effective_base_sha\" >> \"$GITHUB_OUTPUT\"",
            "",
        ),
        (
            'git --no-replace-objects rev-list --parents -n 1 "$MERGE_SHA"',
            'git --no-replace-objects rev-list --parents -n 1 "$MERGE_SHA" || true',
        ),
    ),
)
def test_daily_model_scope_contract_rejects_effective_base_mutations(
    needle: str, replacement: str
) -> None:
    text = boundaries.DAILY_MODEL_MAINTENANCE_PR_WORKFLOW.read_text(encoding="utf-8")
    assert needle in text

    errors = boundaries.validate_daily_model_pr_scope_contract(
        text.replace(needle, replacement, 1)
    )

    assert errors


def test_daily_model_volume_v2_runtime_markdown_contract_is_exact_and_fail_closed() -> None:
    text = boundaries.DAILY_MODEL_MAINTENANCE_PR_WORKFLOW.read_text(encoding="utf-8")

    assert boundaries.validate_daily_model_volume_v2_runtime_markdown_contract(text) == []
    assert text.count(boundaries.VOLUME_V2_RUNTIME_BUILD_COMMAND) == 1
    assert text.count(boundaries.VOLUME_V2_RUNTIME_VALIDATE_COMMAND) == 1
    assert text.index(boundaries.VOLUME_V2_RUNTIME_BUILD_COMMAND) < text.index(
        boundaries.VOLUME_V2_RUNTIME_VALIDATE_COMMAND
    )
    volume_job = boundaries.workflow_job_block(text, "volume_v2_research")
    assert all(
        volume_job.count(path) == 1
        for path in boundaries.VOLUME_V2_RUNTIME_ARTIFACT_PATHS
    )
    assert all(
        token not in text
        for token in boundaries.VOLUME_V2_RETIRED_NORMALIZATION_TOKENS
    )


@pytest.mark.parametrize(
    "retired_token",
    boundaries.VOLUME_V2_RETIRED_NORMALIZATION_TOKENS,
)
def test_daily_model_volume_v2_runtime_contract_rejects_retired_normalization_tokens(
    retired_token: str,
) -> None:
    text = boundaries.DAILY_MODEL_MAINTENANCE_PR_WORKFLOW.read_text(encoding="utf-8")

    errors = boundaries.validate_daily_model_volume_v2_runtime_markdown_contract(
        f"{text}\n# {retired_token}\n"
    )

    assert any("retired Volume V2 normalization token/job" in error for error in errors)


@pytest.mark.parametrize(
    ("old", "new", "expected"),
    (
        (
            boundaries.VOLUME_V2_RUNTIME_BUILD_COMMAND,
            "python scripts/build_volume_v2_warrant_lineage_history_audit.py",
            "default/full",
        ),
        (
            boundaries.VOLUME_V2_RUNTIME_VALIDATE_COMMAND,
            boundaries.VOLUME_V2_RUNTIME_VALIDATE_COMMAND + " || true",
            "masked",
        ),
        (
            boundaries.VOLUME_V2_RUNTIME_VALIDATE_COMMAND,
            boundaries.VOLUME_V2_RUNTIME_VALIDATE_COMMAND
            + "\n          python scripts/validate_volume_v2_warrant_lineage_history_audit.py --phase full",
            "script reference must be unique",
        ),
        (
            boundaries.VOLUME_V2_RUNTIME_BUILD_COMMAND,
            boundaries.VOLUME_V2_RUNTIME_BUILD_COMMAND
            + "\n          "
            + boundaries.VOLUME_V2_RUNTIME_BUILD_COMMAND,
            "exactly once",
        ),
        (
            boundaries.VOLUME_V2_RUNTIME_BUILD_COMMAND
            + "\n          "
            + boundaries.VOLUME_V2_RUNTIME_VALIDATE_COMMAND,
            boundaries.VOLUME_V2_RUNTIME_VALIDATE_COMMAND
            + "\n          "
            + boundaries.VOLUME_V2_RUNTIME_BUILD_COMMAND,
            "must follow",
        ),
        (
            "            docs/latest/volume_v2_warrant_lineage_history_audit_latest.csv \\\n",
            "",
            "exact4 artifact diff gate",
        ),
    ),
)
def test_daily_model_volume_v2_runtime_markdown_contract_rejects_mutations(
    old: str,
    new: str,
    expected: str,
) -> None:
    text = boundaries.DAILY_MODEL_MAINTENANCE_PR_WORKFLOW.read_text(encoding="utf-8")
    assert old in text

    errors = boundaries.validate_daily_model_volume_v2_runtime_markdown_contract(
        text.replace(old, new, 1)
    )

    assert any(expected in error for error in errors), errors


def test_daily_full_preflight_artifact_is_bound_to_exact_source_sha() -> None:
    text = (ROOT / ".github" / "workflows" / "daily_full_pipeline.yml").read_text(encoding="utf-8")

    assert "source_sha: ${{ steps.decision.outputs.source_sha }}" in text
    assert 'handle.write(f"source_sha={source_sha}\\n")' in text
    assert "market_session_preflight_identity.json" in text
    assert '"daily_market_session_preflight_identity_v1"' in text
    assert "materialize_market_session_preflight_artifact" in text
    assert text.count("runner.temp }}/daily-market-session-preflight") == 3
    assert text.count("materialize_market_session_preflight_artifact(") == 2
    assert 'Path("market_session_preflight_identity.json")' not in text
    assert '(artifact_root / "market_session_preflight_identity.json")' in text
    assert text.count("from scripts.market_session_calendar import (") == 2
    assert text.count("ref: ${{ needs.market-session-preflight.outputs.source_sha }}") == 2
    assert text.count("CURRENT_HEAD=\"$(git rev-parse HEAD)\"") >= 2
    assert "REMOTE_MAIN=\"$(git rev-parse origin/main)\"" not in text


def test_daily_full_failed_recovery_retry_contract_is_explicit_and_paired() -> None:
    text = (ROOT / ".github" / "workflows" / "daily_full_pipeline.yml").read_text(
        encoding="utf-8"
    )

    assert boundaries.validate_daily_failed_recovery_retry_contract(text) == []
    assert text.count("recovery_reservation_commit_sha:") == 1
    assert text.count("recovery_retry_of_run_id:") == 1
    assert "failed-recovery retry run id requires a reservation commit" in text
    assert "failed-recovery retry requires recovery_expected_head_sha" in text
    assert "if expected_head and event_head != expected_head:" in text
    assert "verify-retry-runs" in text
    assert "collect-retry-runs" in text
    assert "daily-full-retry-{0}" in text
    assert "daily-full-retry-{0}-{1}" not in text
    assert "--reservation-commit-sha" in text
    assert '--expected-head-sha "${{ github.sha }}"' in text
    assert "--reservation-path" in text
    assert "--retry-of-run-id" in text
    group_line = next(
        line for line in text.splitlines() if "daily-full-retry-{0}" in line
    )
    retry_branch = group_line.split("||", 1)[0]
    retry_format = retry_branch.split("&&", 1)[1].strip()
    assert retry_format == (
        "format('daily-full-retry-{0}', "
        "inputs.recovery_source_bundle_trading_date)"
    )
    assert retry_branch.count("inputs.recovery_retry_of_run_id") == 1
    assert "recovery_correlation_id" not in retry_branch


def test_daily_full_failed_recovery_retry_contract_rejects_missing_guards() -> None:
    text = (ROOT / ".github" / "workflows" / "daily_full_pipeline.yml").read_text(
        encoding="utf-8"
    )

    for required in (
        "recovery_reservation_commit_sha:",
        "recovery_retry_of_run_id:",
        "failed-recovery retry run id requires a reservation commit",
        "failed-recovery retry requires recovery_expected_head_sha",
        "if expected_head and event_head != expected_head:",
        "Validate bounded failed-recovery retry history",
        "collect-retry-runs",
        "verify-retry-runs",
        "daily-full-retry-{0}",
        '--reservation-commit-sha "${{ inputs.recovery_reservation_commit_sha }}"',
        '--reservation-path "${{ inputs.recovery_reservation_path }}"',
        '--retry-of-run-id "${{ inputs.recovery_retry_of_run_id }}"',
        '--expected-head-sha "${{ github.sha }}"',
    ):
        mutated = text.replace(required, "disabled-retry-contract-token")
        assert boundaries.validate_daily_failed_recovery_retry_contract(mutated)
    group_line = next(
        line for line in text.splitlines() if "daily-full-retry-{0}" in line
    )
    raw_retry_id_bound = group_line.replace(
        "format('daily-full-retry-{0}', inputs.recovery_source_bundle_trading_date)",
        "format('daily-full-retry-{0}-{1}', inputs.recovery_source_bundle_trading_date, "
        "inputs.recovery_retry_of_run_id)",
        1,
    )
    assert boundaries.validate_daily_failed_recovery_retry_contract(
        text.replace(group_line, raw_retry_id_bound)
    )
    correlation_bound = group_line.replace(
        "format('daily-full-retry-{0}', inputs.recovery_source_bundle_trading_date)",
        "format('daily-full-retry-{0}-{1}', inputs.recovery_source_bundle_trading_date, "
        "inputs.recovery_correlation_id)",
        1,
    )
    assert boundaries.validate_daily_failed_recovery_retry_contract(
        text.replace(group_line, correlation_bound)
    )


def test_authority_workflow_scanner_includes_yaml_suffix(tmp_path: Path) -> None:
    workflow_root = tmp_path / ".github" / "workflows"
    workflow_root.mkdir(parents=True)
    yml = workflow_root / "one.yml"
    yaml = workflow_root / "two.yaml"
    yml.write_text("name: one\n", encoding="utf-8")
    yaml.write_text("name: two\n", encoding="utf-8")

    assert boundaries.workflow_paths(workflow_root) == [yml, yaml]


def test_daily_workflow_requires_current_usable_warrant_fetch_with_evidence() -> None:
    daily_text = (ROOT / ".github" / "workflows" / "daily_full_pipeline.yml").read_text(
        encoding="utf-8"
    )
    warrant_text = (ROOT / ".github" / "workflows" / "warrant_flow.yml").read_text(
        encoding="utf-8"
    )

    assert "python scripts/fetch_official_warrant_daily.py --require-current-usable" in daily_text
    assert "timeout-minutes: 18" in daily_text
    assert 'OFFICIAL_WARRANT_FETCH_MAX_SECONDS: "180"' in daily_text
    assert 'OFFICIAL_WARRANT_FETCH_ATTEMPTS: "3"' in daily_text
    assert 'OFFICIAL_WARRANT_FETCH_RETRY_SLEEP_SECONDS: "180"' in daily_text
    assert "python scripts/validate_warrant_source_status.py --allow-noncritical-grace" in daily_text
    assert "- name: Upload warrant fetch evidence" in daily_text
    assert "output/latest/warrant_daily_fetch_latest.md" in daily_text
    assert "output/latest/warrant_source_status_latest.md" in daily_text
    assert "output/latest/warrant_source_status_latest.json" in daily_text
    assert "output/debug/warrant_fetch_debug_latest.md" in daily_text
    assert "output/debug/warrant_fetch_debug_latest.csv" in daily_text
    assert "python scripts/fetch_official_warrant_daily.py --require-current-usable" in warrant_text
    assert "python scripts/validate_warrant_source_status.py --require-formal-current" in warrant_text
    assert "validate_warrant_source_status.py --allow-noncritical-grace" not in warrant_text


def test_daily_workflow_publishes_as_published_model_snapshots() -> None:
    text = (ROOT / ".github" / "workflows" / "daily_full_pipeline.yml").read_text(
        encoding="utf-8"
    )

    audit_source_publish_start = text.index(
        "- name: Publish and validate volume v2 audit-source snapshots"
    )
    lineage_audit_start = text.index(
        "- name: Build volume v2 lineage audit from published snapshots"
    )
    operation_adapter_start = text.index(
        "- name: Build volume v2 formal operation adapter"
    )
    remaining_artifacts_start = text.index("- name: Build remaining daily model artifacts")
    post_audit_publish_start = text.index(
        "- name: Publish and validate post-audit daily model snapshots"
    )
    catalyst_validation_start = text.index(
        "- name: Validate catalyst layer"
    )

    audit_source_publish_block = text[
        audit_source_publish_start:lineage_audit_start
    ]
    lineage_audit_block = text[lineage_audit_start:operation_adapter_start]
    operation_adapter_block = text[
        operation_adapter_start:remaining_artifacts_start
    ]
    post_audit_publish_block = text[
        post_audit_publish_start:catalyst_validation_start
    ]

    assert text.count("python scripts/update_daily_published_model_snapshots.py") == 3
    assert text.count("python scripts/validate_daily_published_model_snapshots.py") == 3
    assert text.count("python scripts/build_volume_v2_warrant_lineage_history_audit.py") == 1
    assert text.count("python scripts/validate_volume_v2_warrant_lineage_history_audit.py") == 1
    assert text.count("python scripts/build_daily_volume_breakout_operation_section.py") == 1

    assert audit_source_publish_block.count("--artifact-id model_signals_for_report") == 2
    assert audit_source_publish_block.count("--artifact-id all_candidates_source_rows") == 2
    assert "--revision-reason daily_full_volume_v2_audit_sources" in (
        audit_source_publish_block
    )
    assert "--artifact-id data_freshness" not in audit_source_publish_block
    assert "--artifact-id volume_breakout_operation_section" not in (
        audit_source_publish_block
    )
    assert "python scripts/validate_daily_canonical_field_lineage.py" in (
        audit_source_publish_block
    )
    assert (
        "python scripts/validate_daily_published_model_snapshots.py --phase runtime"
        in audit_source_publish_block
    )
    assert (
        audit_source_publish_block.index(
            "python scripts/update_daily_published_model_snapshots.py"
        )
        < audit_source_publish_block.index(
            "python scripts/validate_daily_published_model_snapshots.py"
        )
        < audit_source_publish_block.index(
            "python scripts/validate_daily_canonical_field_lineage.py"
        )
    )

    lineage_commands = tuple(
        line.strip()
        for line in lineage_audit_block.splitlines()
        if line.strip().startswith("python ")
    )
    assert lineage_commands == (
        "python scripts/build_volume_v2_warrant_lineage_history_audit.py --phase runtime",
        "python scripts/validate_volume_v2_warrant_lineage_history_audit.py --phase runtime",
    )
    assert "python scripts/build_daily_volume_breakout_operation_section.py" in (
        operation_adapter_block
    )
    assert (
        "python scripts/validate_daily_volume_breakout_operation_section.py --output-only"
        in operation_adapter_block
    )

    for artifact_id in (
        "data_freshness",
        "model_summary_for_report",
        "model_registry",
        "model_parameters",
        "volume_breakout_operation_section",
        "volume_breakout_operation_evidence_audit",
        "w_bottom_right_side_operation_section",
        "neckline_volume_breakout_confirmation_operation_section",
    ):
        assert post_audit_publish_block.count(f"--artifact-id {artifact_id}") == 1
    assert "--revision-reason daily_full_post_audit_artifacts" in (
        post_audit_publish_block
    )
    assert "--artifact-id model_signals_for_report" not in post_audit_publish_block
    assert "--artifact-id all_candidates_source_rows" not in post_audit_publish_block
    assert (
        "python scripts/build_volume_v2_warrant_lineage_history_audit.py"
        not in post_audit_publish_block
    )
    assert (
        "python scripts/validate_volume_v2_warrant_lineage_history_audit.py"
        not in post_audit_publish_block
    )
    assert any(
        line.strip()
        == "python scripts/validate_daily_published_model_snapshots.py --phase runtime"
        for line in post_audit_publish_block.splitlines()
    )
    assert (
        post_audit_publish_block.index(
            "python scripts/update_daily_published_model_snapshots.py"
        )
        < post_audit_publish_block.index(
            "python scripts/validate_daily_published_model_snapshots.py"
        )
        < post_audit_publish_block.index(
            "python scripts/validate_daily_canonical_field_lineage.py"
        )
    )

    assert "git add output/history/daily_candidate_models/ || true" in text
    assert "git add output/history/daily_model_snapshots/ || true" not in text
    assert (
        "git add output/history/daily_model_snapshots/"
        "daily_published_model_snapshot_manifest.csv"
    ) not in text
    assert "python scripts/stage_daily_published_snapshot_revisions.py" in text
    assert (
        text.index("- name: Build daily candidate model layer")
        < audit_source_publish_start
        < lineage_audit_start
        < operation_adapter_start
        < remaining_artifacts_start
        < text.index("- name: Guard daily freshness before publishing")
        < text.index("- name: Build daily market report artifacts")
        < post_audit_publish_start
        < text.index("- name: Commit report artifacts, packets, and rules first")
    )
    authority_prepare_start = text.index(
        "- name: Prepare daily authority release before immutable snapshot finalization"
    )
    final_snapshot_start = text.index(
        "- name: Publish final immutable freshness snapshot revision"
    )
    commit_start = text.index("- name: Commit report artifacts, packets, and rules first")
    final_snapshot_block = text[final_snapshot_start:commit_start]
    assert authority_prepare_start < final_snapshot_start < commit_start
    assert "python scripts/update_daily_published_model_snapshots.py" in final_snapshot_block
    assert (
        "run: python scripts/validate_daily_published_model_snapshots.py --phase runtime"
        in final_snapshot_block
    )


def test_docs_daily_rules_match_authoritative_rules() -> None:
    authoritative = (ROOT / "rules" / "daily_stock_candidate_rules.md").read_text(
        encoding="utf-8"
    )
    published = (ROOT / "docs" / "rules" / "daily_stock_candidate_rules.md").read_text(
        encoding="utf-8"
    )

    assert published == authoritative
    assert "six ChatGPT-side PDF deliverables" in published
    assert "four ChatGPT-side PDF deliverables" not in published
    assert "approximately 126 trading days" in published
    assert "180-day windows" not in published


def test_docs_master_rules_match_authoritative_rules() -> None:
    authoritative = (ROOT / "rules" / "master_priority_rules.md").read_text(
        encoding="utf-8"
    )
    published = (ROOT / "docs" / "rules" / "master_priority_rules.md").read_text(
        encoding="utf-8"
    )

    assert published == authoritative


def test_thread_workflow_points_to_canonical_pdf_generator() -> None:
    text = (ROOT / "docs" / "CODEX_THREAD_WORKFLOW.md").read_text(encoding="utf-8")

    assert "scripts/run_chatgpt_daily_report_entrypoint.py" in text
    assert "scripts/generate_chatgpt_side_daily_reports.py" in text
    assert "renderer, not the official entrypoint" in text
    assert "generate_repo_chatgpt_side_reports.py" not in text


def test_chatgpt_daily_usage_prompt_uses_official_entrypoint_not_pages_first() -> None:
    text = (ROOT / "docs" / "CHATGPT_DAILY_REPORT_USAGE_PROMPT.md").read_text(
        encoding="utf-8"
    )

    assert "scripts/run_chatgpt_daily_report_entrypoint.py --source-gate-only" in text
    assert "git show origin/main" in text
    assert "chatgpt_daily_report_packet_latest.txt" in text
    assert "六份" in text
    assert "chatgpt_daily_report_runtime_manifest.json" in text
    assert "優先讀 GitHub Pages" not in text
    assert "如果 Pages 讀不到，再讀 raw" not in text
    assert "請同時提供四份成品" not in text
    assert "daily_market_curated_pdf_pages_url" not in text


def test_repo_agent_rules_default_to_independent_business_surfaces() -> None:
    text = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
    workflow_text = (ROOT / "docs" / "CODEX_THREAD_WORKFLOW.md").read_text(
        encoding="utf-8"
    )

    assert "All business-facing code in this repository defaults to independent ownership." in text
    assert "Changing A must not silently change B." in text
    assert "Stock model parameters, thresholds, scoring weights, ranking rules, and gates" in text
    assert "Business-facing code defaults to independent ownership." in workflow_text


def test_repo_agent_rules_require_completion_claim_evidence() -> None:
    text = (ROOT / "AGENTS.md").read_text(encoding="utf-8")

    assert "Completion Claim Evidence Gate" in text
    assert "completion_state=complete" in text
    assert "PR number and URL" in text
    assert "Merge commit on `main`" in text
    assert "Post-merge official `main` workflow run id and conclusion" in text
    assert "Local post-merge validators or tests" in text
    assert "Runtime behavior or user-facing artifact inspection result" in text
    assert "Direct clickable links to generated PDF files" in text
    assert "folder plus exact PDF filenames" in text
    assert "Final `git status --short --branch` state" in text
    assert "`remaining blocker`" in text
    assert "main_workflow_passed_pending_artifact_inspection" in text
    assert "renderer consumed the dedicated adapter" in text
    assert "PDF contract/replay validation passed after merge" in text
    assert "produced PDF link evidence" in text
    assert "no generated PDF file" in text
    assert "PDF folder\nlink is available" in text


def test_formal_model_change_rules_include_pdf_operation_adapter_gate() -> None:
    agents = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
    model_contract = (ROOT / "docs" / "stock_model_contract_governance.md").read_text(
        encoding="utf-8"
    )
    pdf_contract = (ROOT / "docs" / "daily_pdf_contract_consumer_governance.md").read_text(
        encoding="utf-8"
    )

    for text in (agents, model_contract):
        assert "operation-row adapter" in text
        assert "model_operation_readiness_latest.csv" in text
        assert "pdf_integration_status=pdf_integrated_daily_adapter" in text

    assert "presentation_allowed=False" in agents
    assert "PDF renderer must not convert candidate signal rows" in agents
    assert "daily PDF renderer must not infer buyable, active, pending, exit, or stop-loss lifecycle rows" in model_contract
    assert "Registry approval alone does not authorize the PDF renderer to infer lifecycle" in pdf_contract


def test_formal_model_change_rules_require_close_confirmed_operation_prices() -> None:
    agents = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
    model_contract = (ROOT / "docs" / "stock_model_contract_governance.md").read_text(
        encoding="utf-8"
    )
    price_pullback_spec = (
        ROOT / "docs" / "specs" / "price_pullback_23ema_operation_candidate_spec.md"
    ).read_text(encoding="utf-8")

    for text in (agents, model_contract):
        assert "Formal operation buy/sell/stop/profit-taking rules" in text
        assert "close-confirmed by" in text
        assert "next trading day open" in text
        assert "after a qualifying close confirmation" in text
        assert "same-day close" in text
        assert "intraday high/low as formal entry" in text
        assert "profit-taking, win, failure, or realized-return prices" in text
        assert "research-only observation" in text
        assert "price_pullback_23ema" in text
        assert "research_only_intraday_trigger" in text
        assert "close_prev20_high_break_same_day_close" in text

    assert "Formal Price Confirmation Boundary" in price_pullback_spec
    assert "Intraday high/low observations must not be used as" in price_pullback_spec
    assert "realized execution prices" in price_pullback_spec
    assert "intraday high touches the signal-day previous 20-day high" in price_pullback_spec
    assert "research_only_intraday_trigger" in price_pullback_spec
    assert "close breaks the signal-day previous 20-day high, then sell at the next" in price_pullback_spec
    assert "close_prev20_high_break_same_day_close" in price_pullback_spec
    assert "known only after that close" in price_pullback_spec
    assert boundaries.validate_model_operation_price_confirmation_rules() == []


def test_operation_price_confirmation_validator_fails_closed_when_rule_missing(
    tmp_path,
    monkeypatch,
) -> None:
    rule_file = tmp_path / "rule.md"
    rule_file.write_text(
        "Formal operation buy/sell/stop/profit-taking rules must be close-confirmed by default.",
        encoding="utf-8",
    )

    monkeypatch.setattr(
        boundaries,
        "MODEL_OPERATION_PRICE_CONFIRMATION_RULE_LITERALS",
        {
            rule_file: {
                "must not use intraday high/low as formal entry, exit, stop, profit-taking, win, failure, or realized-return prices": (
                    "test operation price rule"
                ),
            },
        },
    )

    errors = boundaries.validate_model_operation_price_confirmation_rules()

    assert errors
    assert "test operation price rule" in errors[0]


def test_daily_staged_path_validator_accepts_current_staged_set() -> None:
    result = subprocess.run(
        ["python", "scripts/validate_daily_staged_paths.py"],
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=True,
    )

    assert result.returncode == 0, result.stdout + result.stderr


def test_daily_staged_path_forbidden_patterns_cover_tdcc_and_research_outputs() -> None:
    examples = [
        "output/latest/tdcc_weekly_candidate_full_latest.pdf",
        "docs/latest/tdcc_signal_effectiveness_latest.md",
        "output/history/research/daily_model_parameter_research.csv",
        "output/latest/weekly_surge_strict_parameter_search_latest.csv",
        "output/latest/daily_model_parameter_recommendations_latest.md",
    ]

    for example in examples:
        assert any(
            validate_daily_staged_paths.fnmatch.fnmatch(example, pattern)
            for pattern in validate_daily_staged_paths.FORBIDDEN_STAGED_PATTERNS
        ), example


def test_research_workflow_does_not_stage_generated_recommendations_as_config() -> None:
    workflow = (ROOT / ".github" / "workflows" / "research_backtest_pipeline.yml").read_text(
        encoding="utf-8"
    )
    recommender = (ROOT / "scripts" / "build_daily_model_parameter_recommendations.py").read_text(
        encoding="utf-8"
    )

    assert "git add config/daily_model_parameter_recommendations.csv" not in workflow
    assert "CONFIG_CSV" not in recommender
    assert 'Path("config/daily_model_parameter_recommendations.csv")' not in recommender


def test_historical_structured_source_replay_workflow_is_fail_closed() -> None:
    text = boundaries.HISTORICAL_SOURCE_REPLAY_WORKFLOW.read_text(encoding="utf-8")

    assert boundaries.validate_historical_source_replay_workflow(text) == []


def test_historical_structured_source_replay_workflow_wires_optional_price_high_water() -> None:
    text = boundaries.HISTORICAL_SOURCE_REPLAY_WORKFLOW.read_text(encoding="utf-8")

    assert "price_history_high_water_date:" in text
    assert "PRICE_HISTORY_HIGH_WATER_DATE: ${{ inputs.price_history_high_water_date }}" in text
    assert text.count(
        '--price-history-high-water-date "$PRICE_HISTORY_HIGH_WATER_DATE"'
    ) == 4
    assert 'if [ -z "$PRICE_HISTORY_HIGH_WATER_DATE" ]; then\n            git add data/daily_price/' in text
    assert "git add output/latest/official_daily_price_latest.csv" in text
    assert text.count(boundaries.HISTORICAL_REPLAY_FRESHNESS_STAGE_COMMAND) == 1


def test_historical_replay_freshness_staging_narrow_exception_rejects_mutations() -> None:
    text = boundaries.HISTORICAL_SOURCE_REPLAY_WORKFLOW.read_text(encoding="utf-8")
    command = boundaries.HISTORICAL_REPLAY_FRESHNESS_STAGE_COMMAND
    assert boundaries.validate_historical_source_replay_workflow(text) == []

    mutants = {
        "missing_csv": "git add output/latest/data_freshness_latest.md",
        "missing_md": "git add output/latest/data_freshness_latest.csv",
        "broad_directory": "git add output/latest/",
        "glob": "git add output/latest/data_freshness_latest.*",
        "conditional_carrier": f"if true; then {command}; fi",
        "extra_market_session": (
            f"{command} output/latest/market_session_status_latest.json"
        ),
        "extra_release": f"{command} output/latest/daily_authority_release_latest.json",
    }
    for label, replacement in mutants.items():
        errors = boundaries.validate_historical_source_replay_workflow(
            text.replace(command, replacement, 1)
        )
        assert errors, label

    duplicate = text.replace(command, f"{command}\n          {command}", 1)
    assert boundaries.validate_historical_source_replay_workflow(duplicate)

    wrong_step = text.replace(
        f"- name: {boundaries.HISTORICAL_REPLAY_FRESHNESS_STAGE_STEP}",
        "- name: Wrong artifact-family staging step",
        1,
    )
    assert boundaries.validate_historical_source_replay_workflow(wrong_step)


def test_historical_replay_freshness_stage_exception_is_path_scoped() -> None:
    command = boundaries.HISTORICAL_REPLAY_FRESHNESS_STAGE_COMMAND
    assert boundaries.git_add_command_covers_authority(command)
    assert boundaries.HISTORICAL_SOURCE_REPLAY_WORKFLOW.name == (
        "historical_structured_source_replay.yml"
    )
    assert (ROOT / ".github/workflows/event_catalyst_update.yml") != (
        boundaries.HISTORICAL_SOURCE_REPLAY_WORKFLOW
    )


def test_historical_structured_source_replay_rejects_broad_stage_and_retry_push() -> None:
    text = boundaries.HISTORICAL_SOURCE_REPLAY_WORKFLOW.read_text(encoding="utf-8")
    text += "\nrun: git add -A\nrun: scripts/ci_push_with_retry.sh\n"

    errors = boundaries.validate_historical_source_replay_workflow(text)

    assert any("broad-stage" in error for error in errors)
    assert any("moving main" in error for error in errors)


def test_historical_structured_source_replay_rejects_runtime_static_block() -> None:
    text = boundaries.HISTORICAL_SOURCE_REPLAY_WORKFLOW.read_text(encoding="utf-8")
    text = text.replace(
        "      - name: Replay structured objective sources in ascending order",
        "      - name: Validate repository automation boundaries\n"
        "        run: python scripts/validate_repo_production_inventory.py\n\n"
        "      - name: Replay structured objective sources in ascending order",
        1,
    )

    errors = boundaries.validate_historical_source_replay_workflow(text)

    assert any("must not run repo-static governance" in error for error in errors)
