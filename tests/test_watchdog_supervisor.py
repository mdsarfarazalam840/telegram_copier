"""Tests for the copier watchdog decision logic (pure, no network)."""

from __future__ import annotations

import importlib.util
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def load_supervisor():
    spec = importlib.util.spec_from_file_location("_watchdog_supervisor", ROOT / "watchdog_supervisor.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


NOW = datetime(2026, 12, 19, 18, 0, 0, tzinfo=timezone.utc)


def _z(dt: datetime) -> str:
    return dt.isoformat().replace("+00:00", "Z")


def run(status: str, *, run_id: int, minutes_ago: float, started_minutes_ago: float | None = None,
        conclusion: str | None = None) -> dict:
    stamp = _z(NOW - timedelta(minutes=minutes_ago))
    entry = {"id": run_id, "status": status, "created_at": stamp, "updated_at": stamp}
    if started_minutes_ago is not None:
        entry["run_started_at"] = _z(NOW - timedelta(minutes=started_minutes_ago))
    if conclusion:
        entry["conclusion"] = conclusion
    return entry


def test_running_copier_is_left_alone() -> None:
    module = load_supervisor()
    decision = module.evaluate([run("in_progress", run_id=1, minutes_ago=30, started_minutes_ago=30)], NOW)
    assert decision["status"] == "RUNNING"
    assert decision["dispatch"] is False
    assert decision["cancel_ids"] == []


def test_queued_successor_is_left_alone() -> None:
    module = load_supervisor()
    runs = [
        run("completed", run_id=1, minutes_ago=31, conclusion="success"),
        run("queued", run_id=2, minutes_ago=0.1),
    ]
    decision = module.evaluate(runs, NOW)
    assert decision["status"] == "QUEUED"
    assert decision["dispatch"] is False


def test_just_finished_run_gets_a_grace_period() -> None:
    module = load_supervisor()
    runs = [run("completed", run_id=1, minutes_ago=0.2, conclusion="success")]  # 12s ago
    decision = module.evaluate(runs, NOW, grace_seconds=45)
    assert decision["status"] == "JUST_DONE"
    assert decision["dispatch"] is False


def test_stale_copier_is_dispatched() -> None:
    module = load_supervisor()
    runs = [run("completed", run_id=1, minutes_ago=9, conclusion="success")]
    decision = module.evaluate(runs, NOW)
    assert decision["status"] == "STALE"
    assert decision["dispatch"] is True
    assert "9.0 min ago" in decision["detail"]


def test_no_runs_ever_dispatches() -> None:
    module = load_supervisor()
    decision = module.evaluate([], NOW)
    assert decision["status"] == "STALE"
    assert decision["dispatch"] is True


def test_hung_run_is_cancelled_not_dispatched() -> None:
    module = load_supervisor()
    runs = [run("in_progress", run_id=7, minutes_ago=400, started_minutes_ago=400)]
    decision = module.evaluate(runs, NOW, stale_run_seconds=330 * 60)
    assert decision["status"] == "HUNG"
    assert decision["dispatch"] is False
    assert decision["cancel_ids"] == [7]


def test_normal_five_hour_run_is_not_treated_as_hung() -> None:
    module = load_supervisor()
    runs = [run("in_progress", run_id=7, minutes_ago=299, started_minutes_ago=299)]
    decision = module.evaluate(runs, NOW, stale_run_seconds=330 * 60)
    assert decision["status"] == "RUNNING"


def test_stuck_queued_run_is_cancelled() -> None:
    module = load_supervisor()
    runs = [run("queued", run_id=9, minutes_ago=40)]
    decision = module.evaluate(runs, NOW, stuck_queued_seconds=15 * 60)
    assert decision["status"] == "STUCK"
    assert decision["cancel_ids"] == [9]
    assert decision["dispatch"] is False


def test_duplicate_queued_runs_keep_only_the_oldest() -> None:
    module = load_supervisor()
    runs = [
        run("queued", run_id=11, minutes_ago=2),
        run("queued", run_id=12, minutes_ago=1),
    ]
    decision = module.evaluate(runs, NOW)
    assert decision["status"] == "QUEUED"
    assert decision["cancel_ids"] == [12]
    assert decision["dispatch"] is False


# --- the gh CLI bug: every mutation must carry the "api" subcommand -----------


class _FakeProc:
    returncode = 0
    stdout = ""
    stderr = ""


def test_gh_api_refuses_a_command_without_the_api_subcommand() -> None:
    """Regression: `gh -X POST repos/...` failed with 'unknown command' for a day."""
    module = load_supervisor()
    ok, err = module.gh_api(["-X", "POST", "repos/o/r/actions/workflows/copier-loop.yml/dispatches"])
    assert ok is False
    assert "api" in err


def test_dispatch_copier_passes_the_api_subcommand(monkeypatch) -> None:
    module = load_supervisor()
    calls: list[list[str]] = []

    def fake_run(cmd, **kwargs):  # noqa: ANN001, ANN003
        calls.append(list(cmd))
        proc = _FakeProc()
        proc.stdout = "" if "dispatches" in " ".join(cmd) else "{}"
        return proc

    monkeypatch.setattr(module.subprocess, "run", fake_run)

    sup = module.Supervisor("o/r")
    # stop the verification poll right after the first check
    monkeypatch.setattr(sup, "fetch_runs", lambda: [{"status": "queued", "id": 1}])
    assert sup.dispatch_copier(18000) is True

    assert calls, "dispatch must call gh"
    assert calls[0][:2] == ["gh", "api"], calls[0]
    assert "dispatches" in " ".join(calls[0])
    assert "inputs[loop_seconds]=18000" in calls[0]


def test_cancel_and_enable_pass_the_api_subcommand(monkeypatch) -> None:
    module = load_supervisor()
    calls: list[list[str]] = []

    def fake_run(cmd, **kwargs):  # noqa: ANN001, ANN003
        calls.append(list(cmd))
        return _FakeProc()

    monkeypatch.setattr(module.subprocess, "run", fake_run)

    sup = module.Supervisor("o/r")
    assert sup.cancel(123) is True
    ok, _ = module.gh_api(["api", "-X", "PUT", f"{sup.copier}/enable"])
    assert ok is True

    assert all(c[:2] == ["gh", "api"] for c in calls), calls
    assert any("/runs/123/cancel" in " ".join(c) for c in calls)
    assert any(c[-1].endswith("/enable") for c in calls)


def test_check_workflow_state_re_enables_only_inactivity_disabled(monkeypatch) -> None:
    module = load_supervisor()
    dispatched: list[list[str]] = []

    def fake_run(cmd, **kwargs):  # noqa: ANN001, ANN003
        joined = " ".join(cmd)
        if joined.endswith("/enable") or "PUT" in cmd:
            dispatched.append(list(cmd))
            return _FakeProc()
        proc = _FakeProc()
        if "/runs" in joined:
            proc.stdout = "{}"
        else:
            proc.stdout = '{"state": "disabled_inactivity"}'
        return proc

    monkeypatch.setattr(module.subprocess, "run", fake_run)
    sup = module.Supervisor("o/r")
    state = sup.check_workflow_state()
    assert state == "active"
    assert dispatched and dispatched[0][:2] == ["gh", "api"]


# --- circuit breaker: a revoked session must not spawn a failing run a minute --


def _short_failure(run_id: int, *, minutes_ago: float) -> dict:
    entry = run("completed", run_id=run_id, minutes_ago=minutes_ago, conclusion="failure")
    created = NOW - timedelta(minutes=minutes_ago)
    entry["created_at"] = _z(created)
    entry["updated_at"] = _z(created + timedelta(seconds=40))  # failed fast
    return entry


def test_three_fast_failures_trip_the_breaker() -> None:
    module = load_supervisor()
    runs = [
        _short_failure(1, minutes_ago=6),
        _short_failure(2, minutes_ago=4),
        _short_failure(3, minutes_ago=2),
    ]
    decision = module.evaluate(runs, NOW)
    assert decision["status"] == "BROKEN"
    assert decision["dispatch"] is False
    assert "SESSION_STRING" in decision["detail"]


def test_breaker_retries_after_cooldown() -> None:
    module = load_supervisor()
    runs = [
        _short_failure(1, minutes_ago=50),
        _short_failure(2, minutes_ago=45),
        _short_failure(3, minutes_ago=40),  # 40 min ago > 30 min cooldown
    ]
    decision = module.evaluate(runs, NOW, broken_cooldown_seconds=30 * 60)
    assert decision["status"] == "STALE"
    assert decision["dispatch"] is True


def test_breaker_resets_after_a_success() -> None:
    module = load_supervisor()
    runs = [
        run("completed", run_id=1, minutes_ago=10, conclusion="success"),
        _short_failure(2, minutes_ago=8),
        _short_failure(3, minutes_ago=5),
    ]
    decision = module.evaluate(runs, NOW)
    assert decision["status"] == "STALE"
    assert decision["dispatch"] is True


def test_long_failures_do_not_trip_the_breaker() -> None:
    """A 5-hour run that failed at the end is not a 'short fast failure'."""
    module = load_supervisor()
    runs = []
    for i in range(3):
        entry = run("completed", run_id=10 + i, minutes_ago=30 + i, conclusion="failure")
        entry["created_at"] = _z(NOW - timedelta(minutes=300 + i))
        runs.append(entry)
    decision = module.evaluate(runs, NOW, short_failure_seconds=600)
    assert decision["status"] == "STALE"


def test_pending_run_from_concurrency_is_treated_as_queued() -> None:
    """GitHub reports concurrency-queued runs as 'pending', not 'queued'."""
    module = load_supervisor()
    decision = module.evaluate([run("pending", run_id=3, minutes_ago=0.5)], NOW)
    assert decision["status"] == "QUEUED"
    assert decision["dispatch"] is False
