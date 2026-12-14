"""Export an existing Telethon SQLite session file to a StringSession string.

No network connection and no login code are required: the auth key is read
straight from the session file.

Warning: never use the exported string while another process still uses the
same .session file for the same account. Telegram invalidates duplicated auth
keys (AuthKeyDuplicatedError) and both logins stop working.
"""

import argparse
import os
import re
import sqlite3
import sys

from telethon.crypto import AuthKey
from telethon.sessions import StringSession


def _session_path(name: str) -> str:
    if name.endswith(".session"):
        return name
    return name + ".session"


def _read_session(path: str) -> tuple[int, str, int, bytes]:
    if not os.path.isfile(path):
        raise FileNotFoundError(f"Session file not found: {path}")
    uri = "file:" + path.replace("\\", "/") + "?mode=ro"
    connection = sqlite3.connect(uri, uri=True)
    try:
        row = connection.execute(
            "select dc_id, server_address, port, auth_key from sessions"
        ).fetchone()
    finally:
        connection.close()
    if not row:
        raise ValueError(f"No session row in {path}")
    dc_id, server_address, port, auth_key = row
    if not auth_key:
        raise ValueError(f"Session file {path} has no auth key (not logged in)")
    return dc_id, server_address, port, auth_key


def _to_string_session(dc_id: int, server_address: str, port: int, auth_key: bytes) -> str:
    session = StringSession()
    session.set_dc(dc_id, server_address, port)
    session.auth_key = AuthKey(auth_key)
    return session.save()


def _update_env(env_path: str, session_string: str) -> None:
    line = f"SESSION_STRING={session_string}"
    existing = ""
    if os.path.isfile(env_path):
        with open(env_path, "r", encoding="utf-8") as handle:
            existing = handle.read()
    pattern = re.compile(r"^SESSION_STRING=.*$", re.MULTILINE)
    if pattern.search(existing):
        updated = pattern.sub(line, existing)
    else:
        separator = "" if not existing or existing.endswith("\n") else "\n"
        updated = existing + separator + line + "\n"
    with open(env_path, "w", encoding="utf-8") as handle:
        handle.write(updated)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Convert an existing Telethon .session file into a StringSession."
    )
    parser.add_argument(
        "--session-file",
        default=_session_path(os.getenv("SESSION_NAME", "telegram_copier")),
        help="Path to the existing SQLite session file (default: telegram_copier.session).",
    )
    parser.add_argument(
        "--write-env",
        metavar="PATH",
        help="Also write or replace SESSION_STRING in this env file, e.g. .env",
    )
    parser.add_argument(
        "--print-string",
        action="store_true",
        help="Print the session string to stdout (default: hide it, only report length).",
    )
    args = parser.parse_args()

    try:
        dc_id, server_address, port, auth_key = _read_session(args.session_file)
    except Exception as exc:
        print(f"Error: {exc}")
        return 1

    session_string = _to_string_session(dc_id, server_address, port, auth_key)
    print(f"Read session file: {args.session_file}")
    print(f"DC {dc_id} ({server_address}:{port}), auth key {len(auth_key)} bytes")
    print(f"SESSION_STRING length: {len(session_string)}")

    if args.write_env:
        _update_env(args.write_env, session_string)
        print(f"Wrote SESSION_STRING to: {args.write_env}")

    if args.print_string:
        print("\nSESSION_STRING:\n")
        print(session_string)

    print(
        "\nDo not run this session file and the exported string at the same time "
        "for the same account: Telegram invalidates duplicated auth keys."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
