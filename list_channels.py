"""List every channel / group this Telegram account can see, with IDs.

Read-only: it connects, reads the dialog list, prints a table and writes
`channels.json` (+ `channels.csv`). It never sends, joins or copies anything.

Usage (from the repo root):

    python list_channels.py                     # all dialogs
    python list_channels.py --broadcast-only    # only broadcast channels
    python list_channels.py --min-participants 1000
    python list_channels.py --session-string "$SESSION_STRING"

Output:
    channels.json   full records
    channels.csv    id,type,title,username,participants,noforwards
    + a copy-paste ready SOURCE_CHANNEL_IDS line at the end

WARNING: one Telegram session must not be used by two runtimes at the same
time. If the Appwrite function is live with the same SESSION_STRING (exported
from this same .session file), stop its schedule first, or you risk
AuthKeyDuplicatedError invalidating the session for good.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import json
import os
import sys
from typing import Any

try:
    from dotenv import load_dotenv
except ImportError:  # pragma: no cover - optional
    load_dotenv = None


def _env(name: str, default: str = "") -> str:
    return (os.getenv(name) or default).strip()


def _force_utf8_console() -> None:
    """Windows consoles default to cp1252 and crash on emoji in channel titles."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except Exception:  # noqa: BLE001 - never fail because of console setup
                pass


def _kind(entity: Any) -> str:
    name = type(entity).__name__
    if name == "Channel":
        return "channel" if getattr(entity, "broadcast", False) else "supergroup"
    if name == "Chat":
        return "group"
    if name == "User":
        return "bot" if getattr(entity, "bot", False) else "user"
    return name.lower()


def _admin_flags(entity: Any) -> tuple[bool, bool]:
    """(creator, admin) from the dialog entity, best effort."""
    creator = bool(getattr(entity, "creator", False))
    rights = getattr(entity, "admin_rights", None) or getattr(entity, "admin_rights", None)
    return creator, rights is not None


def _record(dialog: Any) -> dict[str, Any]:
    entity = dialog.entity
    kind = _kind(entity)
    username = getattr(entity, "username", None) or ""
    participants = int(
        getattr(entity, "participants_count", 0) or getattr(entity, "members_count", 0) or 0
    )
    creator, admin = _admin_flags(entity)
    return {
        "id": int(dialog.id),
        "type": kind,
        "title": dialog.name or "",
        "username": username,
        "participants": participants,
        "noforwards": bool(getattr(entity, "noforwards", False)),
        "creator": creator,
        "admin": admin,
        "unread": int(getattr(dialog, "unread_count", 0) or 0),
    }


FIELDS = [
    "id",
    "type",
    "title",
    "username",
    "participants",
    "noforwards",
    "creator",
    "admin",
    "unread",
]


def _write_outputs(records: list[dict[str, Any]], out_json: str) -> tuple[str, str]:
    """Write JSON + CSV with a stable header even for an empty result."""
    with open(out_json, "w", encoding="utf-8") as handle:
        json.dump(records, handle, ensure_ascii=False, indent=2)
    csv_path = (out_json.rsplit(".", 1)[0] if "." in out_json else out_json) + ".csv"
    with open(csv_path, "w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=FIELDS, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(records)
    return out_json, csv_path


async def _run(args: argparse.Namespace) -> int:
    from telethon import TelegramClient
    from telethon.sessions import StringSession
    from telethon.tl.types import Channel, Chat, User

    api_id = int(_env("API_ID"))
    api_hash = _env("API_HASH")
    if not api_id or not api_hash:
        print("API_ID / API_HASH missing. Put them in .env or the environment.", file=sys.stderr)
        return 2

    session_string = args.session_string or _env("SESSION_STRING")
    if session_string:
        client = TelegramClient(StringSession(session_string), api_id, api_hash)
    else:
        name = args.session_name or _env("SESSION_NAME", "telegram_copier")
        client = TelegramClient(name, api_id, api_hash)

    await client.connect()
    me = await client.get_me()
    if me is None:
        await client.disconnect()
        print(
            "This session has no logged-in user (Telegram returned an empty account).\n"
            "  A dead/logged-out session cannot list anything, so log in again:\n\n"
            "    python generate_session_string.py --qr      # scan the QR with your phone\n\n"
            "  then either paste the printed string into .env as SESSION_STRING=... and re-run\n"
            "  this script, or pass it explicitly:\n\n"
            "    python list_channels.py --session-string \"$SESSION_STRING\"\n",
            file=sys.stderr,
        )
        return 2
    if not await client.is_user_authorized():
        print("Session is not authorized. Run generate_session_string.py first.", file=sys.stderr)
        await client.disconnect()
        return 2

    print(
        f"Connected as: {getattr(me, 'first_name', '')} {getattr(me, 'last_name', '') or ''} "
        f"(id={getattr(me, 'id', 0)}, @{getattr(me, 'username', '') or '-'})",
        flush=True,
    )

    records: list[dict[str, Any]] = []
    entities = (Channel, Chat)
    if args.include_users:
        entities = (Channel, Chat, User)

    # Telethon treats limit=0 as "zero dialogs", not "all": 0 must become None.
    dialog_limit = None if args.limit <= 0 else int(args.limit)
    scanned = 0
    skipped_errors = 0
    async for dialog in client.iter_dialogs(limit=dialog_limit):
        scanned += 1
        if not isinstance(dialog.entity, entities):
            continue
        try:
            record = _record(dialog)
        except Exception as exc:  # noqa: BLE001 - one odd entity must not kill the run
            skipped_errors += 1
            print(f"skipped dialog {getattr(dialog, 'id', '?')}: {type(exc).__name__}: {exc}")
            continue
        if args.broadcast_only and record["type"] != "channel":
            continue
        if record["participants"] and record["participants"] < args.min_participants:
            continue
        records.append(record)
    print(f"Scanned {scanned} dialogs." + (f" Skipped {skipped_errors} unreadable." if skipped_errors else ""))

    await client.disconnect()

    records.sort(key=lambda r: (r["type"], -r["participants"], r["title"].lower()))

    counts: dict[str, int] = {}
    for record in records:
        counts[record["type"]] = counts.get(record["type"], 0) + 1

    print()
    header = f"{'id':>18}  {'type':<10} {'parts':>8}  {'@username':<24} title"
    print(header)
    print("-" * len(header))
    for record in records:
        flag = " [noforwards]" if record["noforwards"] else ""
        print(
            f"{record['id']:>18}  {record['type']:<10} {record['participants']:>8}  "
            f"{('@' + record['username']) if record['username'] else '-':<24} "
            f"{record['title']}{flag}"
        )

    print()
    print(f"Total: {len(records)}  " + "  ".join(f"{k}={v}" for k, v in sorted(counts.items())))

    if not records:
        print(
            "No dialogs matched. Check the filters (--broadcast-only / --min-participants) "
            "or that this account is actually a member of channels.",
            file=sys.stderr,
        )

    out_json = args.out or "channels.json"
    written_json, written_csv = _write_outputs(records, out_json)
    print(f"Wrote {written_json} ({len(records)} rows) and {written_csv}")

    source_ids = [str(record["id"]) for record in records if record["type"] in ("channel", "supergroup")]
    if source_ids:
        print()
        print("Copy-paste for SOURCE_CHANNEL_IDS (all channels + supergroups, newest pick first):")
        print("SOURCE_CHANNEL_IDS=" + ",".join(source_ids))
        print()
        print("Next: python test_batch_local.py --limit 30            # dry run, no sends")
    return 0


def main() -> int:
    if load_dotenv is not None:
        load_dotenv()

    _force_utf8_console()

    parser = argparse.ArgumentParser(description="List channels/groups visible to this account.")
    parser.add_argument("--session-name", default="", help=".session file name (default from SESSION_NAME)")
    parser.add_argument("--session-string", default="", help="use a StringSession instead of a file")
    parser.add_argument("--broadcast-only", action="store_true", help="only broadcast channels")
    parser.add_argument("--min-participants", type=int, default=0, help="skip smaller chats")
    parser.add_argument("--limit", type=int, default=0, help="max dialogs to scan (0 or less = all)")
    parser.add_argument("--include-users", action="store_true", help="also list users and bots")
    parser.add_argument("--out", default="channels.json", help="output JSON path")
    args = parser.parse_args()
    return asyncio.run(_run(args))


if __name__ == "__main__":
    raise SystemExit(main())
