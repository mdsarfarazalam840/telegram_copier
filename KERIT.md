# KERIT.md — Deploying the real-time Telegram copier to a free Python host (Option B)

This document is the single source of truth for running the **persistent Telethon
userbot** (`service/`) on a free host that actually supports a Telegram **userbot**.

It assumes the Option A cron-pinger plan in `PLAN_ENHANCEMENT_REALTIME.md` is
understood; this is the end state for Option B.

## 1. What this deploys

- `service/main.py` — async Telethon userbot that listens to `events.NewMessage`
  and `events.Album` on all 74 source channels and copies them to the destination
  channel in sub-second time.
- Reuses all sanitisation / filtering / ad & GIF blocking / restricted-media
  fallback / state logic from `appwrite/functions/webhook/src/main.py` (imported
  via `PYTHONPATH`, never duplicated).
- Persists state to the **same** Appwrite collection by default, so the Relayroom
  dashboard keeps working unchanged. A local JSON fallback is also available.
- Exposes `GET /health` on `HEALTH_PORT` (default 8080) for an uptime monitor.

## 2. Why Kerit Cloud is not used for this

Kerit Cloud's free product is positioned as **free Discord bot hosting**, requires
a linked Discord account for onboarding, and its free-server Terms forbid
selfbotting / automating a user account. That is incompatible with a Telethon
**userbot** for Telegram, so Kerit is not used as the host for this bot.

This bot is Telegram-only. If you later add a separate Discord bot, Kerit could
be evaluated for that Discord bot specifically — but it is not the target here.

If you later add a separate Discord bot, the clean setup is:
- Telegram copier: this repo's `service/` on a suitable free host, as above.
- Discord bot: separate bot project on Kerit Cloud (if Kerit's Discord terms fit
  that bot's behavior).

Do not try to host a Telegram userbot on Kerit's Discord-bot product.

## 3. Host selection

For the Telegram userbot, the practical requirement is a free host that:

- runs a Python process continuously (no sleep / no "stops after N hours"),
- allows a Telethon user session (session string or session file),
- exposes or forwards an HTTP port for `/health`, or allows an external monitor,
- is acceptable for long-running user-account automation under its Terms.

Candidates from the plan are listed in `PLAN_ENHANCEMENT_REALTIME.md` §4.1. The
exact choice depends on what the host actually allows and how much operational
care you are willing to accept (for example, some free tiers pause without traffic
or require periodic check-ins).

Current guide default assumption: **a free Python/VPS-style host with continuous
runtime and a SESSION_STRING-based Telethon session.** The deploy steps below are
written to be host-agnostic; replace the host-specific provisioning notes with the
actual panel/startup command of the host you choose.

## 4. Prerequisites

1. A working Telethon user session. Generate one locally:
   ```bash
   python generate_session_string.py
   ```
   Copy the printed `SESSION_STRING`. **Use a dedicated session for the host** —
   the same session cannot be used by the Appwrite function at the same time
   (Telegram raises `AuthKeyDuplicatedError`).
2. Appwrite project credentials (so state reuse works):
   `APPWRITE_ENDPOINT`, `APPWRITE_PROJECT_ID`, `APPWRITE_API_KEY`,
   `APPWRITE_DATABASE_ID` (or `APPWRITE_LOGS_DATABASE_ID`),
   `APPWRITE_STATE_COLLECTION_ID`.
3. All filter env vars you already use in Appwrite (see §5).
4. The host session is **different** from the Appwrite function session if both
   ever run live. Recommended migration path is to run only one live runtime at a
   time (§9).

## 5. Environment variables (host)

Reuse every variable the Appwrite function uses, plus host-specific ones.

### Telegram (required)

```
API_ID=<int>
API_HASH=<str>
SESSION_STRING=<str>          # dedicated session for the host
DESTINATION_CHANNEL_ID=<int>
SOURCE_CHANNEL_IDS=<comma list of ints>
SOURCE_CHANNEL_USERNAMES=<optional comma list, aligned with source ids>
```

### Filters (same as function)

```
BLOCK_GENERIC_AD_WORD=0
STRIP_T_LINKS=0
STRIP_YOUTUBE_LINKS=0
FILTER_BAD_WORDS=
BLOCK_COPYRIGHT_MESSAGES=1
BLOCK_FOOTER_AD_MESSAGES=1
COPY_MODE=copy
```

### Appwrite state reuse (recommended)

```
APPWRITE_ENDPOINT=https://fra.cloud.appwrite.io/v1   # or your region
APPWRITE_PROJECT_ID=6996dedc00271499aa0b
APPWRITE_API_KEY=<key with databases.read/write>
APPWRITE_DATABASE_ID=<db id>
APPWRITE_STATE_COLLECTION_ID=telegram_copier_state
APPWRITE_LOGS_DATABASE_ID=<db id>     # optional, for dashboard logs
APPWRITE_LOGS_COLLECTION_ID=telegram_copier_logs
```

### Host-specific

```
HEALTH_PORT=8080
STATE_BACKEND=appwrite            # or "local"
STATE_FILE_PATH=/data/state.json  # used only when STATE_BACKEND=local
LOG_LEVEL=INFO
CATCHUP_LIMIT=200                # messages fetched per source on startup
```

If you choose a host that does not expose HTTP directly, set `HEALTH_PORT` to a
port you can probe from outside the host where possible, or rely on process logs
plus an external monitor that can reach the host another way.

## 6. Host setup (replace with your chosen host's actual steps)

1. Create the free host project / server / container as supported by the provider.
2. Upload the project files. At minimum the upload must include:
   - `service/` (entrypoint, handlers, state, health, config),
   - `appwrite/functions/webhook/src/main.py` (shared core import source),
   - any other files the existing project relies on for imports.
3. Set the start command. The repo's real entrypoint is ``service/main.py``,
   but some panels (e.g. Parkervcp/yolks-style) start a single ``main.py`` from the
   repo root. The repo provides a root ``main.py`` shim that imports and runs
   ``service.main``, so on those panels use:
   ```
   /usr/local/bin/python /home/container/main.py
   ```
   If the panel instead supports a direct module path or a direct ``python service/main.py``
   start, use that. The service is a normal Python process; it does not require a
   special bot-framework runtime.
4. Set the environment variables from §5. Mark `SESSION_STRING` and
   `APPWRITE_API_KEY` as secret where the panel allows it.
5. If the panel supports env vars, set `PYTHONPATH` to include the shared-core
   directory, for example:
   ```
   /app/appwrite/functions/webhook/src
   ```
   The entrypoint also attempts to inject this path itself, so this is a backup,
   not a hard requirement.
6. Enable auto-restart / process restart on crash if the host offers it.
7. If the host uses a persistent disk, ensure the session file path (if you use a
   file session instead of `SESSION_STRING`) and the local state path are on that
   disk. Using `SESSION_STRING` is preferred because it avoids file-session
   management entirely.
8. Recommended first check: run a dry-run locally or in the host shell before
   going live:
   ```
   python service/main.py --dry-run
   ```
   Expect `DRY RUN PASSED`. This validates env vars, shared-core imports, and
   that the health port is bindable without touching Telegram.
9. Deploy / start. Watch the logs for `service ready:`.

## 7. Verification

1. Confirm the process starts without fatal config/session errors.
2. Check that `/health` is reachable where the host exposes it. A healthy response
   includes session connectivity and last-event timing.
3. Post a test message in any source channel. It should appear in the destination
   within about 1 second when the host is live and connected.
4. Watch the host logs for `service ready:` and per-event processing.
5. Confirm Appwrite state rows update (`last_run_ts_ms` / source cursors move) if
   you are using the Appwrite state backend.

## 8. Monitoring (dead-man's switch)

- Create a free uptime monitor that can reach `/health` (or another reachable
  health probe) and alert by email when it is down.
- Use the host's auto-restart feature if available.
- The service reconnects to Telegram automatically with backoff; check logs for
  reconnect messages.
- If the host can go silent without crashing (for example, suspended on idle), add
  a monitor that can detect that, because a process can be "not crashed" but still
  not copying.

## 9. Running alongside / instead of the Appwrite function

- **Recommended migration:** migrate fully to the host for the live pass. Generate
  one new session for the host; stop the Appwrite function's live pass (disable its
  schedule or set a very long interval). Keep the function deployed for date-mode /
  `COPY_ALL` / backfill / manual runs, but run it **mutually exclusively** with the
  host (stop the host first, run the function, then restart the host).
- Do **not** run both with the same session — Telegram raises
  `AuthKeyDuplicatedError`.
- Option A (external cron pinger) can stay as a fallback dead-man's switch.

Do not run Option A and Option B as live copy paths at the same time by default.
If you keep both deployed, run them mutually exclusively, or use Option A purely as
a dead-man's switch for the host.

## 10. Database / state notes for this bot

For the Telegram copier itself, you do **not** need to stand up a new database to
copy Telegram messages. The runtime needs are small:

- A Telegram session, provided as `SESSION_STRING` (preferred) or a session file.
- Optional local state in a JSON file if you set `STATE_BACKEND=local`.
- Optional Appwrite state reuse if you want the existing dashboard to keep showing
  progress.

If your Wispbyte-style host offers MariaDB / PostgreSQL / Redis, you can use one of
them if you actually need a database for another service on the same server. For
this bot alone, that is not required.

If you do use a host database for something else, keep the copier config separate:
the copier does not depend on that database unless you explicitly point it at one
for state.

## 11. Rollback

1. Stop the app on the host.
2. Re-enable the Appwrite function schedule (`interval: 60` in `appwrite.json`,
   redeploy if changed) if you want the function to own live copying again.
3. Revoke the host's session in Telegram (Settings → Devices) if desired.
4. State in Appwrite is shared, so no data is lost when switching between runtimes.

## 12. Troubleshooting

- `SESSION_STRING is not authorized` → regenerate the session string locally and
  update the env var.
- `AuthKeyDuplicatedError` → another runtime is using the same session; stop the
  other runtime or generate a new session.
- `/health` shows `session_ok: false` → check Telegram connectivity / credentials
  in host logs; the service will retry automatically.
- Missing messages after a restart → the startup catch-up fetches
  `CATCHUP_LIMIT` (default 200) messages per source newer than the saved cursor;
  raise it if downtime was long.
- Appwrite state not updating → verify `APPWRITE_*` env vars and that the API key
  has database read/write scope; state still works locally but the dashboard may
  not reflect host progress.
- Host seems alive but not copying → check for idle-suspension behavior on the host
  and for Telegram disconnect/reconnect in logs.
- High memory → the 20 MB cap (`RESTRICTED_MEDIA_FALLBACK_MAX_BYTES`) already
  limits protected-media re-uploads; reduce `CATCHUP_LIMIT` if needed.

## 13. Files used for Option B

```
telegram_copier/service/__init__.py
telegram_copier/service/main.py
telegram_copier/service/handlers.py
telegram_copier/service/state.py
telegram_copier/service/health.py
telegram_copier/service/config.py
telegram_copier/service/requirements.txt
telegram_copier/service/Dockerfile
telegram_copier/tests/test_service_handlers.py
telegram_copier/KERIT.md
```

No changes to the Appwrite function, collection schema, or existing tests
(the full suite stays green: 142 passed).

## 14. Local validation before deploy

Before deploying to a host, validate locally with dummy safe values:

```bash
API_ID=1 API_HASH=x SESSION_STRING=x \
DESTINATION_CHANNEL_ID=-1001000000002 SOURCE_CHANNEL_IDS=-1001000000001 \
APPWRITE_ENDPOINT=https://fra.cloud.appwrite.io/v1 \
APPWRITE_PROJECT_ID=6996dedc00271499aa0b \
APPWRITE_API_KEY=x \
APPWRITE_DATABASE_ID=1 \
APPWRITE_STATE_COLLECTION_ID=telegram_copier_state \
HEALTH_PORT=8080 \
python service/main.py --dry-run
```

Expect `DRY RUN PASSED` and a port-binding check in the log. If env is missing,
expect a clear `CONFIG ERROR` and a non-zero exit.

Build version used by the service:
`SERVICE_BUILD_VERSION = "2026-11-15-option-b-v1"`.
Function baseline: `2026-11-15-auto-continue-v6`.
