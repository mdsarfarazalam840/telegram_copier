"""One-off: strip promo footer lines from messages already in the destination.

The copier now strips the Darkflix Vault / @allhty4ku / @DarkVIPown signatures
from new copies, but messages copied before that fix still carry them. This
script walks the destination channel and edits each affected message in place
(no re-send, no new message, message order untouched).

Dry run by default: it only reports what it would change.

Usage (from the repo root):

    python cleanup_destination_footers.py                 # dry run, last 3000 messages
    python cleanup_destination_footers.py --limit 500     # only the newest 500
    python cleanup_destination_footers.py --apply         # really edit them
    python cleanup_destination_footers.py --apply --limit 0   # whole history

WARNING: do not run this while the GitHub Actions copier is connected with the
same SESSION_STRING. Pause the workflow first, run this, then resume it.
"""

from __future__ import annotations

import argparse
import asyncio
import importlib.util
import os
import sys
import time
from pathlib import Path
from typing import Any

try:
    from dotenv import load_dotenv
except ImportError:  # pragma: no cover
    load_dotenv = None

ROOT = Path(__file__).resolve().parent
CORE_PATH = ROOT / "appwrite" / "functions" / "webhook" / "src" / "main.py"


def load_core() -> Any:
    spec = importlib.util.spec_from_file_location("_telegram_copier_core", CORE_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _env(name: str, default: str = "") -> str:
    return (os.getenv(name) or default).strip()


async def run(args: argparse.Namespace) -> int:
    if load_dotenv is not None:
        load_dotenv(ROOT / ".env")

    core = load_core()
    os.environ.setdefault("BLOCK_FOOTER_AD_MESSAGES", "1")

    from telethon import TelegramClient
    from telethon.errors.rpcerrorlist import FloodWaitError, MessageNotModifiedError
    from telethon.sessions import StringSession

    dest = int(args.destination or _env("DESTINATION_CHANNEL_ID"))
    api_id = int(_env("API_ID"))
    api_hash = _env("API_HASH")
    session = _env("SESSION_STRING")
    if not (api_id and api_hash and session and dest):
        print("missing API_ID / API_HASH / SESSION_STRING / DESTINATION_CHANNEL_ID", file=sys.stderr)
        return 2

    client = TelegramClient(StringSession(session), api_id, api_hash)
    await client.connect()

    scanned = 0
    changed = 0
    edited = 0
    would_delete: list[int] = []
    failures = 0
    samples: list[tuple[int, str, str]] = []
    started = time.monotonic()

    try:
        async for msg in client.iter_messages(dest, limit=(args.limit or None)):
            scanned += 1
            if scanned % 250 == 0:
                print(
                    f"  scanned={scanned} changed={changed} edited={edited} "
                    f"({time.monotonic() - started:.0f}s)",
                    flush=True,
                )
            raw = (getattr(msg, "message", None) or "")
            if not raw.strip():
                continue
            cleaned = core._sanitize_message_text(raw)
            if cleaned == raw:
                continue
            changed += 1
            has_media = getattr(msg, "media", None) is not None
            if len(samples) < args.samples:
                samples.append((msg.id, raw, cleaned))

            if not cleaned.strip() and not has_media:
                # nothing left: report only, deleting is a separate decision
                would_delete.append(msg.id)
                continue

            if not args.apply:
                edited += 1  # what would be edited
                continue

            for attempt in range(3):
                try:
                    await client.edit_message(dest, msg.id, cleaned or "", link_preview=False)
                    edited += 1
                    break
                except MessageNotModifiedError:
                    break
                except FloodWaitError as exc:
                    wait = int(getattr(exc, "seconds", 0) or 0)
                    print(f"  flood wait {wait}s at msg {msg.id}", flush=True)
                    await asyncio.sleep(min(wait, 300))
                except Exception as exc:  # noqa: BLE001
                    failures += 1
                    print(f"  FAILED msg {msg.id}: {type(exc).__name__}: {exc}", flush=True)
                    break
            if args.pause:
                await asyncio.sleep(args.pause)
    finally:
        await client.disconnect()

    mode = "APPLIED" if args.apply else "DRY RUN"
    print(f"\n[{mode}] scanned={scanned} changed={changed} edited={edited} "
          f"failures={failures} empty_without_media={len(would_delete)} "
          f"elapsed={time.monotonic() - started:.0f}s")
    if would_delete:
        print(f"  message ids with nothing left after stripping (not deleted): {would_delete[:20]}")
    for mid, before, after in samples:
        print(f"\n--- message {mid} ---")
        print("BEFORE:", repr(before[:300]))
        print("AFTER :", repr(after[:300]))
    if not args.apply and changed:
        print("\nnothing was changed; re-run with --apply to edit these messages")
    return 0 if failures == 0 else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--apply", action="store_true", help="edit the messages (default: dry run)")
    parser.add_argument("--limit", type=int, default=3000, help="newest N messages to scan, 0 = all")
    parser.add_argument("--destination", default="", help="override DESTINATION_CHANNEL_ID")
    parser.add_argument("--pause", type=float, default=0.7, help="seconds between edits")
    parser.add_argument("--samples", type=int, default=5, help="how many before/after samples to print")
    args = parser.parse_args()
    return asyncio.run(run(args))


if __name__ == "__main__":
    raise SystemExit(main())
