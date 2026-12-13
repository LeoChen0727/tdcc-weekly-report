from pathlib import Path
import json
import subprocess

import pytest
import yaml

from scripts import validate_apps_script_workflow_triggers as gas

ROOT = Path(__file__).resolve().parents[1]


def test_workflow_has_no_automatic_trigger_or_model_dispatch():
    text = (ROOT / ".github/workflows/stock_data_only.yml").read_text(encoding="utf-8")
    workflow = yaml.safe_load(text)
    triggers = workflow.get("on", workflow.get(True))
    assert set(triggers) == {"workflow_dispatch"}
    assert triggers["workflow_dispatch"]["inputs"]["family"]["options"] == ["daily", "tdcc"]
    assert workflow["jobs"]["collect"]["strategy"]["fail-fast"] is False
    assert workflow["jobs"]["price-history"]["needs"] == "collect"
    assert "always()" in workflow["jobs"]["price-history"]["if"]
    for forbidden in ("gh workflow run", "/dispatches", "stock_daily_monitor.py", "reportlab", "research_backtest_pipeline.yml"):
        assert forbidden not in text
    for job in workflow["jobs"].values():
        checkout = next(s for s in job["steps"] if str(s.get("uses", "")).startswith("actions/checkout@"))
        assert checkout["with"]["ssh-key"] == "${{ secrets.PRODUCTION_ARTIFACT_WRITE_DEPLOY_KEY }}"
        assert checkout["with"]["persist-credentials"] is True


def test_pr_workflow_only_runs_offline_tests_with_read_permissions():
    text = (ROOT / ".github/workflows/stock_data_only_pr_validation.yml").read_text(encoding="utf-8")
    workflow = yaml.safe_load(text)
    assert set(workflow.get("on", workflow.get(True))) == {"pull_request"}
    assert workflow["permissions"] == {"contents": "read"}
    assert "--component" not in text and "--publish" not in text
    assert "secrets." not in text and "gh workflow" not in text
    assert "tests/test_stock_data_only_collection.py" in text
    assert "tests/test_stock_data_only_workflow.py" in text


def scheduled_calls(name, weekday=1, scheduled=True):
    source = (ROOT / "docs/apps_script_workflow_trigger.gs").read_text(encoding="utf-8")
    script = """
const vm = require('vm'); const fs = require('fs');
const payload = JSON.parse(fs.readFileSync(0, 'utf8'));
const calls = [];
const context = { Logger: {log: () => {}}, Utilities: {sleep: () => {}},
 Date: class extends Date { getDay() { return 1; } } };
vm.createContext(context); vm.runInContext(payload.source, context);
context.currentWeekday_ = () => payload.weekday;
context.dispatchWorkflow_ = (workflow, inputs) => calls.push({workflow, inputs});
context.logLatestWorkflowRunsSafe_ = () => {};
context.withScriptLock_ = () => 'manual_path';
if (payload.scheduled) context[payload.name]({triggerUid: 'fixture'});
else context[payload.name]();
process.stdout.write(JSON.stringify(calls));
"""
    result = subprocess.run(["node", "-e", script], input=json.dumps({"source": source, "name": name,
                            "weekday": weekday, "scheduled": scheduled}),
                            capture_output=True, text=True, encoding="utf-8", check=True)
    return json.loads(result.stdout)


@pytest.mark.parametrize("name", gas.SCHEDULED_DATA_ONLY_FUNCTIONS)
def test_timed_handlers_cannot_reach_legacy_models_or_resume(name):
    errors = []
    gas.validate_scheduled_data_only_guards(errors)
    assert errors == []
    calls = scheduled_calls(name)
    if name == "triggerDailyStockMonitor":
        assert calls == [{"workflow": "stock_data_only.yml", "inputs": {"family": "daily"}}]
    elif name == "triggerTdccWeeklyReport":
        assert calls == [{"workflow": "stock_data_only.yml", "inputs": {"family": "tdcc"}}]
    else:
        assert calls == []


@pytest.mark.parametrize("weekday", [0, 6])
def test_daily_timed_event_skips_weekend(weekday):
    assert scheduled_calls("triggerDailyStockMonitor", weekday) == []


def test_manual_daily_path_is_retained():
    assert scheduled_calls("triggerDailyStockMonitor", scheduled=False) == [
        {"workflow": "daily_full_pipeline.yml", "inputs": {"run_raw_health_check": "false"}}]
