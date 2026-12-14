"""Test the new copy batching locally, against real Telegram data.

Two modes:

  dry run (default)  reads the last N messages per source and prints the batch
                     plan: how many `messages.forwardMessages` calls a real run
                     would make, and why each excluded message is excluded.
                     Nothing is sent.

  --copy-to <id>     copies the eligible messages into a channel you own (make a
                     private test channel first). Prints per-call results,
                     copied/skipped and elapsed time. This exercises the real
                     `_deliver_copy_batch` from the function code.

Usage (from the repo root):

    python test_batch_local.py                          # dry run, sources from .env
    python test_batch_local.py --limit 200
    python test_batch_local.py --sources -1001,-1002
    python test_batch_local.py --copy-to -1001234567    # REAL copy into your test channel

WARNING: one Telegram session must not be used by two runtimes at once. Stop the
Appwrite function schedule before running this with the same session, or use a
dedicated local session.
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
except ImportError:  # pragma: no cover - optional
    load_dotenv = None

ROOT = Path(__file__).resolve().parent
CORE_PATH = ROOT / "appwrite" / "functions" / "webhook" / "src" / "main.py"


def load_core() -> Any:
    """Import the function's main.py by path (same trick service/main.py uses)."""
    spec = importlib.util.spec_from_file_location("_telegram_copier_core", CORE_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _env(name: str, default: str = "") -> str:
    return (os.getenv(name) or default).strip()


def _parse_sources(raw: str) -> tuple[int, ...]:
    return tuple(int(part.strip()) for part in raw.split(",") if part.strip())


def _exclusion_reason(core: Any, message: Any) -> str | None:
    """Why a message cannot ride in a batch (None = it can)."""
    if message is None:
        return "missing"
    if getattr(message, "grouped_id", None) is not None:
        return "album"
    if core._is_gif_message(message):
        return "gif"
    text = getattr(message, "message", None) or ""
    if core._should_skip_message_text(text.strip()):
        return "ad/copyright"
    if core._sanitize_message_text(text) != text:
        return "sanitized-text"
    return None


def _plan(core: Any, messages: list[Any]) -> list[tuple[str, list[int]]]:
    """Mirror _CopyBatchQueue: batch consecutive clean IDs, flush on anything else."""
    size = core._copy_batch_size()
    by_id = {int(getattr(m, "id", 0)): m for m in messages}
    plan: list[tuple[str, list[int]]] = []
    pending: list[int] = []
    for message in sorted(messages, key=lambda m: int(getattr(m, "id", 0))):
        mid = int(getattr(message, "id", 0))
        if core._batch_copy_eligible(by_id.get(mid)):
            pending.append(mid)
            if len(pending) >= size:
                plan.append(("batch", list(pending)))
                pending = []
            continue
        if pending:
            plan.append(("batch", list(pending)))
            pending = []
        plan.append(("other", [mid]))
    if pending:
        plan.append(("batch", list(pending)))
    return plan


async def _run(args: argparse.Namespace) -> int:
    from telethon import TelegramClient
    from telethon.sessions import StringSession

    core = load_core()

    api_id = int(_env("API_ID"))
    api_hash = _env("API_HASH")
    if not api_id or not api_hash:
        print("API_ID / API_HASH missing (.env).", file=sys.stderr)
        return 2

    session_string = args.session_string or _env("SESSION_STRING")
    if session_string:
        client = TelegramClient(StringSession(session_string), api_id, api_hash)
    else:
        client = TelegramClient(args.session_name or _env("SESSION_NAME", "telegram_copier"), api_id, api_hash)

    sources = _parse_sources(args.sources) if args.sources else _parse_sources(_env("SOURCE_CHANNEL_IDS") or _env("SOURCE_CHANNEL_ID"))
    if not sources:
        print("No sources. Pass --sources -1001,-1002 or set SOURCE_CHANNEL_IDS in .env.", file=sys.stderr)
        return 2

    if args.batch_size:
        os.environ["COPY_BATCH_SIZE"] = str(args.batch_size)
    os.environ.setdefault("COPY_MODE", "copy")

    dest = int(args.copy_to) if args.copy_to else 0
    configured_dest = int(_env("DESTINATION_CHANNEL_ID") or 0)
    if dest and configured_dest and dest == configured_dest:
        print(
            f"Refusing: --copy-to {dest} equals DESTINATION_CHANNEL_ID. Use a private test channel.",
            file=sys.stderr,
        )
        return 2

    await client.connect()
    me = await client.get_me()
    if me is None:
        await client.disconnect()
        print(
            "This session has no logged-in user (Telegram returned an empty account).\n"
            "  Log in again:  python generate_session_string.py --qr\n"
            "  then put the printed string in .env as SESSION_STRING=... and re-run.",
            file=sys.stderr,
        )
        return 2
    if not await client.is_user_authorized():
        print("Session is not authorized. Run generate_session_string.py first.", file=sys.stderr)
        await client.disconnect()
        return 2

    print(f"Connected as id={getattr(me, 'id', 0)}  mode={'COPY' if dest else 'DRY RUN'}  batch={core._copy_batch_size()}")
    print()

    totals = {"messages": 0, "eligible": 0, "calls": 0, "copied": 0, "skipped": 0}
    for source in sources:
        try:
            entity = await client.get_entity(source)
            title = getattr(entity, "title", None) or getattr(entity, "username", None) or str(source)
            restricted = bool(getattr(entity, "noforwards", False))
        except Exception as exc:  # noqa: BLE001
            print(f"source {source}: cannot resolve ({type(exc).__name__}: {exc})")
            continue

        # Telethon treats limit=0 as "no messages"; 0 must mean "no cap".
        message_limit = None if args.limit <= 0 else int(args.limit)
        messages = [m async for m in client.iter_messages(entity, limit=message_limit)]
        if not messages:
            print(f"[{source}] {title}: no messages fetched (empty channel or no access)")
            print()
            continue
        reasons: dict[str, int] = {}
        for message in messages:
            reason = _exclusion_reason(core, message)
            if reason:
                reasons[reason] = reasons.get(reason, 0) + 1

        plan = _plan(core, messages)
        batch_calls = [len(ids) for kind, ids in plan if kind == "batch"]
        eligible = sum(batch_calls)

        print(f"[{source}] {title}{'  (noforwards)' if restricted else ''}")
        pause = core._copy_batch_pause_seconds()
        pause_total = max(0, len(batch_calls) - 1) * pause
        print(
            f"  fetched={len(messages)} batchable={eligible} "
            f"calls={len(batch_calls)} {batch_calls if batch_calls else ''}"
            + (f"  pacing={pause:g}s/call (~{pause_total:.0f}s of pauses)" if batch_calls else "")
        )
        if reasons:
            print("  excluded: " + ", ".join(f"{k}={v}" for k, v in sorted(reasons.items())))
        if not dest:
            print("  oldest-first preview: " + ", ".join(str(m.id) for m in sorted(messages, key=lambda m: int(m.id))[:12]))
            print()

        totals["messages"] += len(messages)
        totals["eligible"] += eligible
        totals["calls"] += len(batch_calls)

        if dest and eligible:
            ordered = [mid for kind, ids in plan if kind == "batch" for mid in ids]
            started = time.perf_counter()
            copied, skipped, handled, halt = await core._deliver_copy_batch(
                client=client,
                destination_channel_id=dest,
                source_id=int(source),
                message_ids=ordered,
                source_entity_kwargs={"source_entity": entity},
            )
            elapsed = time.perf_counter() - started
            totals["copied"] += copied
            totals["skipped"] += skipped
            print(
                f"  copied={copied} skipped={skipped} handled={len(handled)} "
                f"in {elapsed:.1f}s (halt={halt})"
            )
            if halt is not None:
                print(f"  FLOOD WAIT {halt.seconds}s - the run would queue/stop here")
            print()

    await client.disconnect()

    print(
        f"TOTAL messages={totals['messages']} batchable={totals['eligible']} "
        f"planned_calls={totals['calls']} "
        f"pacing={core._copy_batch_pause_seconds():g}s/call "
        f"(~{max(0, totals['calls'] - len(sources)) * core._copy_batch_pause_seconds():.0f}s of pauses)"
        + (f" copied={totals['copied']} skipped={totals['skipped']}" if dest else "")
    )
    if not dest:
        print()
        print("Nothing was sent. To do a real local copy test, create a private channel you own,")
        print("then run:  python test_batch_local.py --copy-to -100XXXXXXXXXX --limit 50")
    return 0


def _merge_negative_ids(argv: list[str], flags: tuple[str, ...]) -> list[str]:
    """Let `--sources -100123` work: argparse reads a leading '-' as a flag."""
    merged: list[str] = []
    index = 0
    while index < len(argv):
        token = argv[index]
        if token in flags and index + 1 < len(argv):
            merged.append(f"{token}={argv[index + 1]}")
            index += 2
            continue
        merged.append(token)
        index += 1
    return merged


def main() -> int:
    if load_dotenv is not None:
        load_dotenv()

    sys.argv = _merge_negative_ids(list(sys.argv), ("--sources", "--copy-to"))
    parser = argparse.ArgumentParser(description="Dry-run / local-copy test of copy batching.")
    parser.add_argument("--sources", default="", help="comma separated channel ids, e.g. -1001,-1002 (default from .env)")
    parser.add_argument("--limit", type=int, default=50, help="messages to read per source (default 50; 0 = no cap)")
    parser.add_argument("--batch-size", type=int, default=0, help="override COPY_BATCH_SIZE")
    parser.add_argument("--copy-to", default="", help="destination test channel id: really copies")
    parser.add_argument("--session-name", default="", help=".session file name")
    parser.add_argument("--session-string", default="", help="use a StringSession instead")
    args = parser.parse_args()
    return asyncio.run(_run(args))


if __name__ == "__main__":
    raise SystemExit(main())
