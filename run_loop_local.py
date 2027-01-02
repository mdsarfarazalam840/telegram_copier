"""Run the copier from a GitHub Actions runner (or any plain box) — no Appwrite.

Why a loop instead of a 5-minute cron: GitHub bills a job in whole minutes, so
340 one-minute jobs per day cost ~10x more than one job that stays alive and
polls internally. A single job keeps its own schedule, so a 5h40m job at
`LOOP_INTERVAL_SECONDS=60` gives near-real-time copying for ~1,400 minutes a
month instead of ~8,600.

State lives where it always lives: Telegram Saved Messages (`telegram_copier_state_v1`),
so this runtime and the Appwrite function share the same checkpoint. **Never run
both at the same time** — two runtimes on one session risk
`AuthKeyDuplicatedError`, which kills the auth key permanently.

Usage:
    python run_loop_local.py                     # one run, then exit
    python run_loop_local.py --loop               # poll until LOOP_MAX_SECONDS
    python run_loop_local.py --loop --interval 60 --max-seconds 20400

Exit code is 0 unless the run itself raised (so Actions shows red on real failures,
not on a flood wait).
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import sys
import time
import traceback
from pathlib import Path
from typing import Any

try:
    from dotenv import load_dotenv
except ImportError:  # pragma: no cover - optional
    load_dotenv = None

ROOT = Path(__file__).resolve().parent
CORE_PATH = ROOT / "appwrite" / "functions" / "webhook" / "src" / "main.py"


def load_core() -> Any:
    spec = importlib.util.spec_from_file_location("_telegram_copier_core", CORE_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _env_int(name: str, default: int) -> int:
    raw = (os.getenv(name) or "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def _summary(result: dict[str, Any]) -> str:
    keys = (
        "copied",
        "fetched",
        "sources_unchanged",
        "pending_estimate",
        "live_front_copied",
        "skipped_duplicate_recent",
        "skipped_cursor_gate",
        "skipped_blocked_ad",
        "skipped_blocked_gif",
        "source_errors_count",
        "state_saved",
        "state_checkpoints",
        "halted",
        "flood_wait_seconds",
        "partial",
    )
    return " ".join(f"{key}={result.get(key)}" for key in keys if result.get(key) is not None)


def _quiet_telethon_mapping_warning() -> None:
    """Telethon logs a several-KB warning for every partially-forwarded batch.

    We now handle that case explicitly (forward: N of M not confirmed), so the
    raw dump is just noise in the Actions log.
    """
    try:
        import logging

        logging.getLogger("telethon.client.messageparse").setLevel(logging.ERROR)
    except Exception:  # noqa: BLE001
        pass


def main() -> int:
    if load_dotenv is not None:
        load_dotenv()
    _quiet_telethon_mapping_warning()

    parser = argparse.ArgumentParser(description="Run the copier once, or in a polling loop.")
    parser.add_argument("--loop", action="store_true", help="keep running until --max-seconds")
    parser.add_argument(
        "--interval",
        type=int,
        default=_env_int("LOOP_INTERVAL_SECONDS", 60),
        help="seconds between run starts (default 60)",
    )
    parser.add_argument(
        "--max-seconds",
        type=int,
        default=_env_int("LOOP_MAX_SECONDS", 20400),
        help="stop after this many seconds (default 20400 = 5h40m, under the 6h job cap)",
    )
    args = parser.parse_args()

    core = load_core()
    try:
        settings = core._load_settings_from_env()
    except Exception as exc:  # noqa: BLE001
        print(f"CONFIG ERROR: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2

    print(
        f"copier loop: sources={len(settings.source_channel_ids)} "
        f"dest={settings.destination_channel_id} loop={args.loop} "
        f"interval={args.interval}s max={args.max_seconds}s "
        f"budget={settings.backfill_time_budget_seconds}s",
        flush=True,
    )

    deadline = time.monotonic() + max(0, args.max_seconds)
    runs = 0
    hard_failures = 0
    fatal_session = False
    session_auth_error = getattr(core, "SessionAuthError", ())

    while True:
        started = time.monotonic()
        runs += 1
        try:
            result = core._run_once_sync(settings)
            print(f"[run {runs}] {_summary(result)}", flush=True)
            # A run that copies messages without persisting the checkpoint will
            # copy them again next iteration. That is the only duplicate path left,
            # so shout about it instead of printing a quiet zero.
            if int(result.get("copied") or 0) > 0 and not int(result.get("state_saved") or 0):
                print(
                    f"[run {runs}] DUPLICATE RISK: copied={result.get('copied')} but state_saved=0. "
                    "The next run will re-copy the same window. Check ENABLE_TELEGRAM_STATE_FALLBACK "
                    "(must be 1 when there is no APPWRITE_* config) and db_state_last_error.",
                    file=sys.stderr,
                    flush=True,
                )
            if result.get("halted"):
                wait = int(result.get("flood_wait_seconds") or 0)
                if wait:
                    # Sleep the WHOLE wait Telegram asked for (capped at 15 min)
                    # plus a small margin. Sleeps used to be cut at 300 s, so a
                    # 531 s wait was retried after 300 s and flooded again.
                    sleep_s = min(max(wait, 1), 900) + 10
                    print(
                        f"[run {runs}] flood wait {wait}s - pausing {sleep_s}s before the next pass",
                        flush=True,
                    )
                    time.sleep(sleep_s)
        except session_auth_error as exc:  # type: ignore[misc]
            # Retrying cannot fix a revoked/unauthorized session. Abort the whole
            # loop at once (instead of ~60 identical failures over five hours),
            # surface it as an error annotation, and tell the chain step not to
            # start another run.
            fatal_session = True
            hard_failures += 1
            print(f"[run {runs}] FATAL SESSION: {exc}", file=sys.stderr, flush=True)
            print(f"::error title=Copier halted::SESSION_STRING needs to be rotated - {exc}", flush=True)
            github_env = os.getenv("GITHUB_ENV")
            if github_env:
                try:
                    with open(github_env, "a", encoding="utf-8") as fh:
                        fh.write("copier_fatal=1\n")
                except OSError:
                    pass
            break
        except Exception as exc:  # noqa: BLE001 - keep the loop alive like the service does
            hard_failures += 1
            print(f"[run {runs}] FAILED {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
            print(traceback.format_exc(), file=sys.stderr, flush=True)

        if not args.loop:
            break
        # Interval counts from the start of this run, the way a cron grid does.
        remaining = (deadline - time.monotonic())
        if remaining <= 0:
            print("loop budget reached, exiting cleanly", flush=True)
            break
        sleep_for = min(max(0, args.interval - (time.monotonic() - started)), remaining)
        if sleep_for:
            time.sleep(sleep_for)

    print(f"done: runs={runs} failures={hard_failures}", flush=True)
    if fatal_session:
        return 1
    # Honest exit code: half or more of the passes failing is a failed run even
    # if a few early passes succeeded (that used to show a green tick while the
    # session had already died).
    return 1 if hard_failures and hard_failures * 2 >= runs else 0


if __name__ == "__main__":
    raise SystemExit(main())
