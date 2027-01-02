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
import base64
import importlib.util
import json
import os
import sys
import time
import traceback
import urllib.error
import urllib.request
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


FEED_BRANCH = "copier-feed"
FEED_PATH = "feed.json"
FEED_MAX_ITEMS = 300


def _gh_api(method: str, path: str, payload: dict | None = None, token: str = "") -> tuple[int, Any]:
    """Tiny GitHub REST call (urllib only). Returns (status, parsed_json_or_text)."""
    url = f"https://api.github.com/{path.lstrip('/')}"
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    request = urllib.request.Request(url, data=data, method=method)
    request.add_header("Accept", "application/vnd.github+json")
    request.add_header("Authorization", f"Bearer {token}")
    if data is not None:
        request.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            body = response.read().decode("utf-8") or "{}"
            try:
                return response.status, json.loads(body)
            except json.JSONDecodeError:
                return response.status, body
    except urllib.error.HTTPError as exc:
        try:
            return exc.code, json.loads(exc.read().decode("utf-8") or "{}")
        except Exception:  # noqa: BLE001
            return exc.code, {}


def publish_feed_items(items: list[dict], repo: str, token: str, stats: dict | None = None) -> int:
    """Merge new copied-item entries into feed.json on the copier-feed branch.

    The dashboard reads https://raw.githubusercontent.com/<repo>/copier-feed/feed.json,
    so the file has to live on a branch that is not protected (main requires a PR).
    """
    if not (repo and token and items):
        return 0
    status, _ = _gh_api("GET", f"repos/{repo}/git/ref/heads/{FEED_BRANCH}", token=token)
    if status == 404:
        status, main_ref = _gh_api("GET", f"repos/{repo}/git/ref/heads/main", token=token)
        if status != 200 or not isinstance(main_ref, dict):
            raise RuntimeError(f"cannot read main ref (status {status})")
        _gh_api(
            "POST",
            f"repos/{repo}/git/refs",
            {"ref": f"refs/heads/{FEED_BRANCH}", "sha": main_ref["object"]["sha"]},
            token=token,
        )

    existing_items: list[dict] = []
    file_sha = ""
    status, doc = _gh_api("GET", f"repos/{repo}/contents/{FEED_PATH}?ref={FEED_BRANCH}", token=token)
    if status == 200 and isinstance(doc, dict) and doc.get("content"):
        file_sha = str(doc.get("sha") or "")
        try:
            current = json.loads(base64.b64decode(doc["content"]).decode("utf-8"))
            existing_items = list(current.get("items") or [])
        except Exception:  # noqa: BLE001
            existing_items = []

    merged = list(reversed(items)) + existing_items  # newest first
    seen: set[tuple] = set()
    deduped: list[dict] = []
    for entry in merged:
        key = (entry.get("source_id"), entry.get("id"), entry.get("at"))
        if key in seen:
            continue
        seen.add(key)
        deduped.append(entry)
        if len(deduped) >= FEED_MAX_ITEMS:
            break

    payload = {
        "updated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "stats": stats or {},
        "items": deduped,
    }
    body = {
        "message": f"feed: +{len(items)} copied item(s)",
        "content": base64.b64encode(json.dumps(payload, ensure_ascii=False).encode("utf-8")).decode("ascii"),
        "branch": FEED_BRANCH,
    }
    if file_sha:
        body["sha"] = file_sha
    status, _ = _gh_api("PUT", f"repos/{repo}/contents/{FEED_PATH}", body, token=token)
    if status not in (200, 201):
        raise RuntimeError(f"feed write failed (status {status})")
    return len(items)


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
            feed_items = result.get("copied_items") or []
            if feed_items and os.getenv("GH_TOKEN") and os.getenv("REPO"):
                try:
                    stats_snapshot = {
                        k: result.get(k)
                        for k in (
                            "copied",
                            "fetched",
                            "pending_estimate",
                            "live_front_copied",
                            "sources_unchanged",
                            "sources",
                            "partial",
                            "halted",
                            "flood_wait_seconds",
                        )
                    }
                    publish_feed_items(
                        list(feed_items),
                        os.getenv("REPO", ""),
                        os.getenv("GH_TOKEN", ""),
                        stats_snapshot,
                    )
                    print(f"[run {runs}] feed: +{len(feed_items)} copied item(s)", flush=True)
                except Exception as exc:  # noqa: BLE001 - the feed must never fail a pass
                    print(
                        f"[run {runs}] feed publish failed: {type(exc).__name__}: {exc}",
                        flush=True,
                    )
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
