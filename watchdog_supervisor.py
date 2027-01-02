"""Supervisor for the GitHub Actions copier.

Runs inside the watchdog job. Every CHECK_INTERVAL_SECONDS it reads the copier
workflow's recent runs and decides what to do:

    RUNNING   an in_progress copier run exists and is younger than STALE_RUN_MINUTES
    QUEUED    a queued copier run exists (its predecessor dispatched it)
    JUST_DONE the newest completed run ended less than GRACE_SECONDS ago; its own
              chain step owns the handoff, so give it a beat
    HUNG      an in_progress run is older than STALE_RUN_MINUTES -> cancel it, the
              next cycle re-dispatches (state is checkpointed, cancelling is safe)
    STUCK     a queued run sat untouched for STUCK_QUEUED_MINUTES with nothing
              running -> cancel it so a fresh run can start
    STALE     nothing active and the last run ended long ago -> dispatch a copier run
    BROKEN    several recent runs failed fast in a row (almost always a revoked
              SESSION_STRING) -> stop dispatching for BROKEN_COOLDOWN_MINUTES and
              print an error, instead of starting a new failing run every minute

The workflow state is honoured too: disabled_inactivity is re-enabled, while
disabled_manually is left alone.

Running inside one job (rather than relying on the cron) is what makes this
accurate: cron fires late, and GitHub suppresses workflow_run for runs that were
dispatched with GITHUB_TOKEN.

Usage:
    python3 watchdog_supervisor.py          # supervise until LOOP_MINUTES is up
    python3 watchdog_supervisor.py --once   # one cycle, for a manual check
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from typing import Any

COPIER_WORKFLOW = "copier-loop.yml"
WATCHDOG_WORKFLOW = "copier-watchdog.yml"


def _env_int(name: str, default: int) -> int:
    raw = (os.getenv(name) or "").strip()
    if not raw:
        return default
    try:
        return max(0, int(raw))
    except ValueError:
        return default


def parse_ts(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


def evaluate(
    runs: list[dict[str, Any]],
    now: datetime,
    *,
    grace_seconds: int = 45,
    stale_run_seconds: int = 330 * 60,
    stuck_queued_seconds: int = 15 * 60,
    short_failure_seconds: int = 10 * 60,
    broken_streak: int = 3,
    broken_cooldown_seconds: int = 30 * 60,
) -> dict[str, Any]:
    """Decide what the supervisor should do with the copier runs.

    Pure function over the GitHub API payload, so it is unit-tested.
    Returns {"status", "dispatch", "cancel_ids", "detail"}.
    """
    in_progress = [r for r in runs if r.get("status") == "in_progress"]
    # GitHub reports a run queued by a concurrency group as "pending", not
    # "queued" - missing that made the watchdog think the copier was idle.
    QUEUED = ("queued", "pending", "waiting", "requested")
    queued = [r for r in runs if r.get("status") in QUEUED]

    def age_of(run: dict[str, Any]) -> float:
        started = parse_ts(run.get("run_started_at") or run.get("created_at") or run.get("updated_at"))
        if started is None:
            return 0.0
        return max(0.0, (now - started).total_seconds())

    if in_progress:
        hung = [r for r in in_progress if age_of(r) > stale_run_seconds]
        if hung:
            ids = [int(r["id"]) for r in hung]
            first = hung[0]
            return {
                "status": "HUNG",
                "dispatch": False,
                "cancel_ids": ids,
                "detail": (
                    f"run {first['id']} in_progress for {age_of(first) / 60:.0f} min "
                    f"(limit {stale_run_seconds / 60:.0f}) - cancelling so a fresh run can start"
                ),
            }
        first = in_progress[0]
        queued_note = f", {len(queued)} queued" if queued else ""
        return {
            "status": "RUNNING",
            "dispatch": False,
            "cancel_ids": [],
            "detail": f"run {first['id']} in_progress for {age_of(first) / 60:.1f} min{queued_note}",
        }

    if queued:
        oldest = min(queued, key=lambda r: str(r.get("created_at") or ""))
        queued_age = age_of(oldest)
        extra_ids = [int(r["id"]) for r in queued if r is not oldest]
        if queued_age > stuck_queued_seconds:
            return {
                "status": "STUCK",
                "dispatch": False,
                "cancel_ids": [int(oldest["id"])] + extra_ids,
                "detail": (
                    f"run {oldest['id']} queued for {queued_age / 60:.0f} min with nothing running "
                    f"(limit {stuck_queued_seconds / 60:.0f}) - cancelling it"
                ),
            }
        return {
            "status": "QUEUED",
            "dispatch": False,
            "cancel_ids": extra_ids,
            "detail": f"run {oldest['id']} queued (handed off by the previous run)"
            + (f", cancelling {len(extra_ids)} duplicate queued run(s)" if extra_ids else ""),
        }

    completed = [r for r in runs if r.get("status") == "completed"]
    if not completed:
        return {
            "status": "STALE",
            "dispatch": True,
            "cancel_ids": [],
            "detail": "no copier run has ever run - dispatching the first one",
        }

    def duration_of(run: dict[str, Any]) -> float:
        created = parse_ts(run.get("created_at"))
        updated = parse_ts(run.get("updated_at") or run.get("created_at"))
        if created is None or updated is None:
            return 0.0
        return max(0.0, (updated - created).total_seconds())

    ordered = sorted(
        completed, key=lambda r: str(r.get("updated_at") or r.get("created_at") or ""), reverse=True
    )
    # Circuit breaker: a revoked session makes every pass fail within a minute.
    # Without this the watchdog would dispatch a fresh failing run every cycle.
    streak = 0
    for run in ordered:
        if run.get("conclusion") == "failure" and duration_of(run) < short_failure_seconds:
            streak += 1
        else:
            break
    latest = ordered[0]
    finished = parse_ts(latest.get("updated_at") or latest.get("created_at"))
    age = max(0.0, (now - finished).total_seconds()) if finished else 999999.0
    if streak >= broken_streak and age < broken_cooldown_seconds:
        left = max(0.0, (broken_cooldown_seconds - age) / 60)
        return {
            "status": "BROKEN",
            "dispatch": False,
            "cancel_ids": [],
            "detail": (
                f"{streak} copier runs failed fast in a row (last: run {latest['id']} "
                f"{latest.get('conclusion')}) - not dispatching for the next {left:.0f} min. "
                "This usually means SESSION_STRING was revoked: create a new one and update the "
                "GitHub secret, or dispatch manually once it is fixed."
            ),
        }
    if age < grace_seconds:
        return {
            "status": "JUST_DONE",
            "dispatch": False,
            "cancel_ids": [],
            "detail": (
                f"run {latest['id']} ({latest.get('conclusion')}) finished {age:.0f}s ago - "
                "its chain step owns the handoff"
            ),
        }
    return {
        "status": "STALE",
        "dispatch": True,
        "cancel_ids": [],
        "detail": (
            f"no active run; last run {latest['id']} ({latest.get('conclusion')}) "
            f"finished {age / 60:.1f} min ago - dispatching a new copier run"
        ),
    }


# --- GitHub API (thin wrappers kept small so the decision logic stays testable) ---


def gh_api(args: list[str], timeout: int = 60) -> tuple[bool, str]:
    """Call `gh api ...`. Returns (ok, stdout_or_error).

    `args` MUST start with "api". Without it the gh CLI reads the endpoint as a
    command name and fails with `unknown command "repos/..."` - that exact bug
    left the watchdog unable to dispatch for a day, so it is now impossible to
    call this helper without the subcommand.
    """
    if not args or args[0] != "api":
        return False, f"internal error: gh_api requires the 'api' subcommand, got {args[:2]!r}"
    try:
        proc = subprocess.run(
            ["gh", *args],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except Exception as exc:  # noqa: BLE001
        return False, f"{type(exc).__name__}: {exc}"
    if proc.returncode != 0:
        return False, (proc.stderr or proc.stdout or "").strip()[:300]
    return True, proc.stdout.strip()


def gh_json(path: str) -> Any | None:
    ok, out = gh_api(["api", path])
    if not ok:
        print(f"  api error for {path}: {out}", flush=True)
        return None
    try:
        return json.loads(out)
    except json.JSONDecodeError:
        print(f"  bad json from {path}: {out[:160]}", flush=True)
        return None


class Supervisor:
    def __init__(self, repo: str, *, now_fn=datetime.now) -> None:
        self.repo = repo
        self.now_fn = now_fn
        self.copier = f"repos/{repo}/actions/workflows/{COPIER_WORKFLOW}"
        self.watchdog = f"repos/{repo}/actions/workflows/{WATCHDOG_WORKFLOW}"

    def check_workflow_state(self) -> str:
        data = gh_json(self.copier)
        state = str((data or {}).get("state") or "unknown")
        if state == "disabled_inactivity":
            print(f"  copier workflow was auto-disabled for inactivity - enabling it", flush=True)
            ok, err = gh_api(["api", "-X", "PUT", f"{self.copier}/enable"])
            print(f"  enable -> {'ok' if ok else err}", flush=True)
            return "active" if ok else state
        return state

    def fetch_runs(self) -> list[dict[str, Any]]:
        data = gh_json(f"{self.copier}/runs?per_page=20")
        if not isinstance(data, dict):
            return []
        runs = data.get("workflow_runs")
        return runs if isinstance(runs, list) else []

    def cancel(self, run_id: int) -> bool:
        ok, err = gh_api(["api", "-X", "POST", f"repos/{self.repo}/actions/runs/{run_id}/cancel"])
        print(f"  cancel run {run_id} -> {'ok' if ok else err}", flush=True)
        return ok

    def dispatch_copier(self, chain_seconds: int) -> bool:
        ok, err = gh_api(
            [
                "api", "-X", "POST", f"{self.copier}/dispatches",
                "-f", "ref=main",
                "-f", f"inputs[loop_seconds]={chain_seconds}",
            ]
        )
        if not ok:
            print(f"  dispatch failed: {err}", flush=True)
            return False
        # Verify it really appeared: a silent dispatch failure is exactly what this
        # supervisor exists to catch.
        for _ in range(5):
            time.sleep(4)
            runs = self.fetch_runs()
            if any(r.get("status") in ("queued", "pending", "waiting", "in_progress") for r in runs):
                print("  dispatch verified: new copier run is queued", flush=True)
                return True
        print("  dispatch sent but no new run appeared after 20s", flush=True)
        return False

    def cycle(self, chain_seconds: int) -> dict[str, Any]:
        state = self.check_workflow_state()
        if state != "active":
            print(f"  copier workflow state={state} - not touching it", flush=True)
            return {"status": "DISABLED", "dispatch": False, "cancel_ids": [], "detail": state}

        runs = self.fetch_runs()
        decision = evaluate(runs, self.now_fn(timezone.utc))
        print(f"  copier={decision['status']}: {decision['detail']}", flush=True)
        for run_id in decision["cancel_ids"]:
            self.cancel(run_id)
        if decision["dispatch"]:
            decision["dispatch_ok"] = self.dispatch_copier(chain_seconds)
        return decision


def main() -> int:
    parser = argparse.ArgumentParser(description="Supervise the GitHub Actions copier.")
    parser.add_argument("--once", action="store_true", help="run a single check cycle and exit")
    args = parser.parse_args()

    repo = (os.getenv("REPO") or "").strip()
    if not repo:
        print("REPO env var is required (owner/name)", file=sys.stderr)
        return 2

    interval = max(15, _env_int("CHECK_INTERVAL_SECONDS", 60))
    loop_minutes = _env_int("LOOP_MINUTES", 300)
    chain_seconds = _env_int("CHAIN_SECONDS", 18000)
    stale_run_seconds = _env_int("STALE_RUN_MINUTES", 330) * 60
    stuck_queued_seconds = _env_int("STUCK_QUEUED_MINUTES", 15) * 60
    grace_seconds = _env_int("GRACE_SECONDS", 45)
    short_failure_seconds = _env_int("SHORT_FAILURE_MINUTES", 10) * 60
    broken_streak = _env_int("BROKEN_STREAK", 3)
    broken_cooldown_seconds = _env_int("BROKEN_COOLDOWN_MINUTES", 30) * 60

    supervisor = Supervisor(repo)
    deadline = time.monotonic() + (0 if args.once else loop_minutes * 60)
    checks = 0
    print(
        f"watchdog: repo={repo} interval={interval}s loop={loop_minutes}min "
        f"stale_run={stale_run_seconds // 60}min stuck_queued={stuck_queued_seconds // 60}min",
        flush=True,
    )

    while True:
        checks += 1
        started = time.monotonic()
        print(
            f"[check {checks}] {datetime.now(timezone.utc).strftime('%H:%M:%SZ')} "
            f"{_cycle(supervisor, chain_seconds, stale_run_seconds, stuck_queued_seconds, grace_seconds, short_failure_seconds, broken_streak, broken_cooldown_seconds)}",
            flush=True,
        )
        if args.once:
            break
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            print("watchdog loop budget reached, exiting cleanly", flush=True)
            break
        time.sleep(min(max(1.0, interval - (time.monotonic() - started)), remaining))

    print(f"watchdog done: checks={checks}", flush=True)
    return 0


def _cycle(
    supervisor: Supervisor,
    chain_seconds: int,
    stale_run_seconds: int,
    stuck_queued_seconds: int,
    grace_seconds: int,
    short_failure_seconds: int = 600,
    broken_streak: int = 3,
    broken_cooldown_seconds: int = 1800,
) -> str:
    state = supervisor.check_workflow_state()
    if state != "active":
        return f"copier workflow state={state} - not touching it"
    runs = supervisor.fetch_runs()
    decision = evaluate(
        runs,
        supervisor.now_fn(timezone.utc),
        grace_seconds=grace_seconds,
        stale_run_seconds=stale_run_seconds,
        stuck_queued_seconds=stuck_queued_seconds,
        short_failure_seconds=short_failure_seconds,
        broken_streak=broken_streak,
        broken_cooldown_seconds=broken_cooldown_seconds,
    )
    for run_id in decision["cancel_ids"]:
        supervisor.cancel(run_id)
    line = f"copier={decision['status']}: {decision['detail']}"
    if decision["status"] == "BROKEN":
        print(f"::error title=Copier is broken::copier={decision['detail']}", flush=True)
    if decision["dispatch"]:
        ok = supervisor.dispatch_copier(chain_seconds)
        line += " -> dispatched" if ok else " -> DISPATCH FAILED"
        if not ok:
            # Visible in the Actions UI as an annotation: a watchdog that cannot
            # dispatch is a watchdog that is not doing its job.
            print("::error::copier dispatch failed - the copier may stay idle until this is fixed", flush=True)
    return line


if __name__ == "__main__":
    raise SystemExit(main())
