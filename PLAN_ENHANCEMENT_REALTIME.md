# Telegram Copier — Real-Time 24/7 Enhancement Plan

**File:** `PLAN_ENHANCEMENT_REALTIME.md`
**Project:** `telegram_copier` (Appwrite Python 3.12 function + local Telethon client)
**Status:** PLAN ONLY — no code changes, no commits, no deploys yet.
**Created:** 2026-11-14
**Build baseline:** `2026-11-15-auto-continue-v6` (140 tests passing, `py_compile` exit 0)

This document is the single source of truth for moving the copier from
"hourly scheduled polling" to "real-time / near-real-time 24/7 copying"
**without paying for hosting** and **without making a bot admin in any source**
(Option C — Telegram Bot API webhooks — is dropped for that reason).

It covers two complementary strategies:

- **Option A — External free cron pinger** (zero code change, ~1–5 min latency).
- **Option B — Persistent Telethon userbot on a free always-on host** (true sub-second real-time).

They are not mutually exclusive: A is the quick win, B is the end state.
Recommended rollout is A first, then B, then retire A.

---

## 1. Goal & constraints

### Goal
Copy new messages from 74 source channels into 1 destination channel as close to
real time as possible, 24/7, for $0, on the existing Telethon **user session**
(no bot, no admin rights required in sources).

### Hard constraints (from user + platform)
1. No bot admin rights in sources → no Bot API webhooks (Option C dropped).
2. Free hosting only — no paid VPS, no paid cron.
3. No schema changes to Appwrite collections.
4. No unrelated commits; do not commit/deploy until asked.
5. Keep `COPY.md` current; Appwrite Python 3.12 function stays the production path.
6. Manual executions must not time out (async trigger + auto-continue chain, already in place).
7. Existing 140 tests must keep passing; `py_compile` must stay green.

### Latency targets
| Strategy | Typical latency | Worst case | Cost |
|---|---|---|---|
| Current (hourly schedule) | up to 60 min | 60 min + flood wait | $0 |
| Option A (cron pinger, 1 min) | 1–2 min | 5 min (if pinger down) | $0 |
| Option B (persistent userbot) | <1 s | reconnect backoff (s) | $0 |

---

## 2. Decision summary

- **Keep Option C out.** It needs the bot to be an admin in all 74 sources, which the
  user cannot do. Documented here so nobody re-proposes it.
- **Phase 1 = Option A.** Zero code. Configure `cron-job.org` to POST
  `{"async": true}` to the executions endpoint every 1 minute. Reuses the existing
  auto-continue chain to drain backlogs. Effort ~1 hour (mostly setup + docs).
- **Phase 2 = Option B.** Refactor the live pass into `events.NewMessage` /
  `events.Album` handlers on a free always-on host, reusing the function's
  sanitization/filter/restricted-fallback logic. Effort ~2–3 days.
- **Phase 3 = consolidate.** Once B is stable and monitored, raise the Appwrite
  schedule interval to its max (or disable it) and let B own real-time; keep A's
  pinger as a dead-man's switch / fallback. Keep the Appwrite function for
  date-mode / `COPY_ALL` / backfill and manual runs.

---

## 3. Option A — External free cron pinger (zero code)

### 3.1 What it does
A hosted cron service (no server of ours) fires an HTTP request at the Appwrite
executions endpoint on a schedule. Because the request is asynchronous
(`"async": true`), Appwrite returns immediately and the run executes under the
function's own 300 s budget. The existing `AUTO_CONTINUE` chain then drains any
backlog without waiting for the hourly tick.

Net effect: a new message is copied within ~1–2 minutes instead of up to 60,
with no code change and no new infrastructure.

### 3.2 Prerequisites
- Appwrite project `6996dedc00271499aa0b`, function `telegram-copier-webhook`.
- An Appwrite API key with `executions.write` (the function already declares this
  scope; a key with function-execution permission is needed for the pinger).
- Live-mode variables set (see §3.4).
- `run_now.py` already proves the async path works.

### 3.3 cron-job.org setup (recommended provider)

`cron-job.org` is free, supports 1-minute intervals, custom headers, custom
JSON body, email failure alerts, and execution history. No credit card.

Create an account → "Create cronjob" → fill:

| Field | Value |
|---|---|
| Title | `telegram-copier-live-ping` |
| URL | `https://fra.cloud.appwrite.io/v1/functions/telegram-copier-webhook/executions` (use your region endpoint) |
| Request method | `POST` |
| Request headers | `Content-Type: application/json`<br>`X-Appwrite-Project: 6996dedc00271499aa0b`<br>`X-Appwrite-Key: <API_KEY>` |
| Request body | `{"async": true, "method": "POST", "path": "/", "body": "{\"source\":\"cron_pinger\"}"}` |
| Schedule | Every 1 minute (or every 5 minutes to reduce executions) |
| Timezone | UTC |
| Notifications | Enable "notify on failure" (email) |

Notes:
- The body mirrors what `run_now.py` sends so `_request_chain_depth` reads
  `chain=0` and the chain starts fresh each ping (correct — each ping is a new
  trigger, not a continuation).
- If your Appwrite endpoint differs from `fra.cloud.appwrite.io`, use the value
  from `APPWRITE_ENDPOINT` / `_appwrite_endpoint()`.
- Keep the API key in cron-job.org's secret storage; never commit it.

Alternative providers if cron-job.org is unavailable:
- **UptimeRobot** — free HTTP(S) monitor, 5-min minimum on free tier (worse
  latency, but zero setup beyond a URL). Cannot send custom headers/body on free
  tier easily → less suitable; prefer cron-job.org.
- **EasyCron** — 200 exec/day free, 20-min min interval → too coarse.
- **GitHub Actions scheduled workflow** — free, 5-min floor, runs `run_now.py`.
  Good fallback if a hosted cron is undesirable; uses repo secrets.

### 3.4 Live-mode variable checklist (set in Appwrite console)
```
COPY_DATE=none          (or empty)
COPY_ALL=0
BACKFILL_ENABLED=0
RUN_TIME_BUDGET_SECONDS=240
AUTO_CONTINUE=1
AUTO_CONTINUE_MAX_RUNS=10
ENABLE_CURSOR_GATE=1
```
Verify with `python run_now.py` once after changing vars; expect
`build_version=2026-11-15-auto-continue-v6`, `state_saved=1`.

### 3.5 Verification
1. Create the cron job, click "Test run" in cron-job.org → expect HTTP 201 and a
   JSON body with `status: "waiting"` or `"processing"`.
2. Watch Appwrite function logs: a new execution appears within ~1 min, then
   every minute.
3. Post a test message in a source channel → confirm it lands in destination
   within ~2 min.
4. Confirm `copied` increments and `partial`/`continued` behave as documented.
5. Confirm no duplicate executions overlap (auto-continue chain ≤ 10 runs ≈ 40 min;
   a 1-min pinger would queue a new trigger while a chain is still running — see
   risk below).

### 3.6 Risks & mitigations for Option A
- **Overlapping runs.** A 1-min pinger can fire while an auto-continue chain
  (up to 40 min) is still draining a backlog. The function has no distributed
  lock. Mitigation: use a 5-min pinger interval while backlogs exist, or add a
  lightweight "is a run in progress" guard (check `meta.status == running` and
  `last_run_ts_ms` within last 300 s → skip). That guard is a small code change
  worth adding in Phase 1b if overlaps are observed.
- **Execution quota.** 1-min pings ≈ 43,200 exec/month + chains; Appwrite free
  tier allows 750,000/month. Headroom is large but monitor.
- **Pinger downtime** silently reverts to hourly latency. Enable email alerts;
  optionally add a second pinger (UptimeRobot) as backup.
- **API key leakage** in a hosted cron. Use a key scoped to `executions.write`
  only; rotate if exposed.

### 3.7 Files touched (Option A only)
- Docs: `README.md` (add "Real-time via external cron" subsection under
  Deployment), `COPY.md` (add `cron_pinger` to flow summaries), `AGENTS.md`.
- Optional code (Phase 1b, only if overlaps observed): add a run-in-progress
  guard at the top of `main()` in
  `appwrite/functions/webhook/src/main.py`, reading state before doing work.
- No changes to `appwrite.json`, tests, or collection schema.

---

## 4. Option B — Persistent Telethon userbot (true real-time)

### 4.1 Host selection

Free hosts that can run a Python Telethon **userbot** and do not forbid
user-account automation in their Terms:

| Host | RAM | Disk | Sleep | Auto-restart | DB | Deploy | Notes |
|---|---|---|---|---|---|---|---|
| FadeHost | 256 MB | 3 GB | none | yes | — | template/GitHub | 0.25 vCPU; stops after 7 days with no network traffic (restartable) |
| HeavenCloud | 512 MB | 712 MB | none | yes | — | Pterodactyl | 25% CPU; larger RAM headroom |
| Wispbyte | 512 MB | 1 GB | none* | — | MariaDB/Postgres/Redis | upload | *requires login every 14 days |
| NexCloud | 256 MB | 512 MB | none | yes | — | Pterodactyl panel | 50% CPU; Discord-based provisioning |
| Netrun (free) | — | — | 3 h then stops | — | — | upload | Not suitable (needs referrals for 24/7) |

Not used for this project: **Kerit Cloud**. Its free product is
"Free Discord Bot Hosting", requires a Discord account for onboarding, and its
free-server Terms forbid selfbotting / automating a user account. That is
incompatible with a Telethon userbot, so Kerit is excluded from Option B.
See `KERIT.md` §2.

If the user is creating a server on Wispbyte specifically, the relevant point is
that Wispbyte offers MariaDB/PostgreSQL/Redis, but the Telegram copier does not
require a new database to copy Telegram messages. A Telegram session is provided
as `SESSION_STRING`; state can go to Appwrite (recommended) or to a local JSON
file. See `KERIT.md` §10.

Recommendation: pick the free host that actually allows a Telethon userbot and
exposes or allows monitoring of a health port. FadeHost/HeavenCloud/Wispbyte are
documented candidates. Avoid Wispbyte only if the 14-day check-in is a dealbreaker.
Avoid Netrun because it is not truly free 24/7.

If Wispbyte is the chosen host, also remember its 14-day login requirement: make
sure the panel/server stays accessible on that cadence, or choose a different
candidate.

Resource fit: Telethon idle ≈ 40–70 MB RSS; 256 MB is comfortable. Media
download+re-upload for protected channels is the peak; cap at 20 MB
(`RESTRICTED_MEDIA_FALLBACK_MAX_BYTES`) as already done.

### 4.2 Architecture

```
┌──────────────────────────── free host (chosen Python/VPS-style host) ─────────────┐
│  service/main.py  (asyncio + Telethon user session, SESSION_STRING or file)    │
│  ├── events.NewMessage(chats=sources)  → handlers.handle_message              │
│  ├── events.Album(chats=sources)       → handlers.handle_album                 │
│  ├── sanitize/filter/restricted-fallback/dedupe (shared core)                  │
│  ├── state client → Appwrite DB (reuse existing collection) OR local JSON     │
│  └── health HTTP server on :8080  (for an uptime-monitor dead-man's switch)    │
└─────────────────────────────────────────────────────────────────────────────────┘
                              │ HTTPS
                              ▼
        Appwrite DB (state + logs)  +  Telegram (user session)
```

Key property: the host holds the **same** `SESSION_STRING`? No — a Telethon
`StringSession` cannot be used by two runtimes at once (AuthKeyDuplicated). So:
- Option B uses a **separate session** (generate a new `SESSION_STRING` for the
  host), OR
- Migrate fully: stop the Appwrite function's Telegram usage and let only the
  host run, keeping Appwrite for state/DB only.

Recommended: **migrate fully** — generate one new session for the host, retire the
function's live pass (keep function for date-mode/backfill/manual only, with its
own session? No — same account can't have two sessions).

Simpler and safer: keep the Appwrite function using the existing session for
scheduled/backfill/manual, and have the host use a **different Telegram account**
(a second phone number) for real-time. But that changes which account posts
(destination posting rights differ).

Decision needed from user (§8). Default recommendation: migrate fully to the
chosen host for real-time and keep the Appwrite function dormant (schedule
disabled) but available for date-mode/backfill on demand with the same session —
run them **mutually exclusively** (host stopped while function runs, and vice
versa).

### 4.3 Code changes required (new + modified files)

New files (all under `telegram_copier/`):

| File | Purpose |
|---|---|
| `service/main.py` | Entrypoint: load config, connect Telethon, register handlers, health server, graceful shutdown. |
| `service/config.py` | Env loading for host (reuse `config.py` Settings + host-specific vars). |
| `service/handlers.py` | `handle_message`, `handle_album` using shared core. |
| `service/state.py` | Appwrite state client (load/save) for the host; fallback to local JSON file on disk. |
| `service/health.py` | Tiny aiohttp/http.server health endpoint + last-event timestamp. |
| `service/requirements.txt` | telethon, aiohttp, python-dotenv, (appwrite SDK optional — we use urllib like the function). |
| `service/Dockerfile` | For hosts that want a container; also documents runtime. |
| `service/README.md` | Not created yet; deploy + ops belong either in KERIT.md §6 or in a host-specific doc. |

Modified files:

| File | Change |
|---|---|
| `appwrite/functions/webhook/src/main.py` | Extract shared pure logic into a importable module path. Minimal: keep functions where they are; service imports them via `PYTHONPATH=appwrite/functions/webhook/src`. Add `__all__`? Not required. |
| `COPY.md`, `README.md`, `AGENTS.md` | Document Option B. |
| `appwrite.json` | Optionally set function `interval` to a larger value or disable schedule once B is primary (user decision). |

Shared-logic reuse strategy (important):
- The function's `main.py` already contains all sanitization, filtering, ad/GIF
  detection, web-page-media handling, and restricted-media fallback. Rather than
  duplicate, the host sets `PYTHONPATH` to include
  `appwrite/functions/webhook/src` and imports those helpers directly.
- The function's DB helpers (`_appwrite_request_json`, `_load_state`, `_save_state`)
  are also reusable → host persists state to the **same** Appwrite collection,
  so the Relayroom dashboard keeps working unchanged.
- Host-specific code is only: event registration, per-message dedupe against
  state, health endpoint, signal handling. Everything else is imported.

### 4.4 Reusing existing logic — import map

From `appwrite/functions/webhook/src/main.py`, the host reuses:
- `_sanitize_message_text`, `_should_skip_message_text`, `_is_gif_message`,
  `_has_sendable_media`, `_sendable_media_kind`
- `_is_ad_footer_line`, `_scrub_ad_footer_lines`, `_block_footer_ad_messages`
- `_send_media_with_restriction_fallback`, `_repost_messages_without_forward`
- `_get_source_state`, `_set_source_state`, `_copy_state`, `_compact_state_for_save`
- `_appwrite_request_json`, `_load_state`, `_save_state`, `_find_existing_state_record_id`
- `_env_flag`, `_parse_source_ids`-equivalent (`_load_settings_from_env`'s source parsing)
- `FloodHalt` handling pattern

The host does **not** reuse the fetch-window / chunk / backfill / date-mode /
copy-all machinery — those remain in the Appwrite function for manual/batch use.

### 4.5 State persistence strategy
Option B has two viable state backends; recommend Appwrite reuse (keeps dashboard):
- **Appwrite reuse (recommended):** host calls the same `_load_state`/`_save_state`
  against the same collection. State stays in one place; dashboard unchanged.
  Cost: one HTTPS round-trip per message (or batched per album) — acceptable.
  Risk: if Appwrite is down, host must buffer; add local JSON fallback.
- **Local file (simpler, offline-capable):** host writes `state.json` on disk
  next to the session file. Dashboard won't see real-time counters unless we also
  push a summary to Appwrite periodically. Recommend: local file as primary,
  push a compact summary to Appwrite every N seconds / on shutdown.

Decision: start with Appwrite reuse (matches existing dashboard), add local-file
fallback only if Appwrite latency causes missed events. Telethon event handlers
are synchronous-ish; state saves should be fire-and-forget with retry.

### 4.6 Dedupe / cursor handling in event mode
In scheduled mode, dedupe is cursor (`last_id`) + `recent` window. In event mode,
messages arrive once, so dedupe is mainly for:
- Restart recovery: on startup, fetch messages with `id > last_id` for each
  source (one catch-up fetch) to cover downtime.
- Crash safety: persist `last_id` + `recent` after each delivery; on restart,
  catch up from `last_id`.
- Album grouping: Telethon's `events.Album` already groups; handle as one unit.
- Re-delivery guard: check `recent` before posting; skip if present.

Plan: on startup, for each source do `iter_messages(source, min_id=last_id,
reverse=True, limit=200)` catch-up, then switch to live events. This reuses the
existing cursor-drain code path.

### 4.7 Restricted media fallback
Reuse `_send_media_with_restriction_fallback` (already handles
`ChatForwardsRestrictedError`, caption truncation, byte re-upload, 20 MB cap).
No new code.

### 4.8 Album handling
Reuse `events.Album` handler pattern from `main.py` (local), but route through
the shared restricted-fallback path instead of plain `forward_messages`. Albums
must be posted as albums (as_album=True) with sanitized captions.

### 4.9 Health check / watchdog
- Host exposes `GET /health` on port 8080 returning
  `{"status":"ok","last_event_ts":..., "uptime_s":..., "session_ok":true}`.
- A free uptime monitor pings `/health` where the host exposes it (5-min interval
  on common free tiers), with email alert if down.
- The host's own auto-restart, where available, handles process crashes; the health
  ping catches "alive but stuck" (e.g., Telethon disconnected silently). If the host
  can be silently idle-suspended rather than crashed, pair this with a monitor that
  can detect that state as well.
- Telethon reconnect: rely on `client.run_until_disconnected()` + auto-reconnect;
  add an explicit `client.connect()` retry loop with backoff in `service/main.py`.

### 4.10 Deploy steps (host-agnostic; fill in your chosen host's panel)

1. Create the host project / server / container as supported by the chosen provider.
2. Upload `telegram_copier/`, including `service/` and
   `appwrite/functions/webhook/src/main.py` (shared core import source).
3. Set the start command: `python service/main.py` (or `python -m service.main`).
4. Set environment variables (§4.11). Mark `SESSION_STRING` and `APPWRITE_API_KEY`
   as secret where the panel allows it.
5. Provide the Telegram session as `SESSION_STRING` (recommended, no file needed)
   by running `generate_session_string.py` locally and copying the output.
   Alternatively, upload a `.session` file if the host prefers file-based sessions.
6. Enable auto-restart on crash if the host offers it.
7. Deploy / start; verify `/health` returns ok and a test message copies in <1 s.
8. Point an uptime monitor at `/health` if the host exposes it.

Example panel-specific variants: for a Pterodactyl-style host, set the startup
command and env vars in the panel and upload files through the files interface;
for an upload-based host, zip `telegram_copier/` and upload it; for a git-based
host, connect the repository and set the start command + env vars.

If the chosen host is Wispbyte specifically, use the upload path: zip
`telegram_copier/` and upload it through the panel, then set the start command +
env vars there. Do not zip `graphify-out/` or other caches.

### 4.11 Environment variables (host)
Reuse all function vars plus host-specific:
```
API_ID=<int>
API_HASH=<str>
SESSION_STRING=<str>          # dedicated session for the host
DESTINATION_CHANNEL_ID=<int>
SOURCE_CHANNEL_IDS=<comma list of ints>
SOURCE_CHANNEL_USERNAMES=<optional comma list, aligned with source ids>

# filters (same as function)
BLOCK_GENERIC_AD_WORD=0
STRIP_T_LINKS=0
STRIP_YOUTUBE_LINKS=0
FILTER_BAD_WORDS=
BLOCK_COPYRIGHT_MESSAGES=1
BLOCK_FOOTER_AD_MESSAGES=1
COPY_MODE=copy

# Appwrite (for state reuse) — optional
APPWRITE_ENDPOINT=https://fra.cloud.appwrite.io/v1   # or your region
APPWRITE_PROJECT_ID=6996dedc00271499aa0b
APPWRITE_API_KEY=<key with databases.read/write>
APPWRITE_DATABASE_ID=<db id>
APPWRITE_STATE_COLLECTION_ID=telegram_copier_state
APPWRITE_LOGS_DATABASE_ID=<db id>     # optional, for dashboard logs
APPWRITE_LOGS_COLLECTION_ID=telegram_copier_logs

# host-specific
HEALTH_PORT=8080
STATE_BACKEND=appwrite            # or "local"
STATE_FILE_PATH=/data/state.json  # used only when STATE_BACKEND=local
LOG_LEVEL=INFO
CATCHUP_LIMIT=200                # messages fetched per source on startup
```

If you are using Wispbyte specifically, note that it offers MariaDB/PostgreSQL/Redis,
but the Telegram copier does not require a new database to copy Telegram messages.
Use `SESSION_STRING` for the Telegram session and choose `STATE_BACKEND=appwrite`
(recommended) or `local` with a JSON file. See `KERIT.md` §10.

### 4.12 Monitoring & alerting
- Free uptime monitor: 5-min `/health` ping where the host exposes it, email alert
  on down.
- Host panel logs for stdout/stderr.
- Telethon connection state logged every 60 s ("connected / disconnected").
- Optional: push a heartbeat to Appwrite `telegram_copier_logs` every 5 min so
  the Relayroom dashboard shows host liveness. Keep it lightweight.

If the chosen host is Wispbyte, remember the 14-day login requirement when setting
up monitoring and any panel access; make sure someone can still reach the panel on
that cadence, or choose a different candidate.

Kerit Cloud is not used for this bot: its free product is Discord-bot hosting and
its free-server Terms forbid selfbotting / user-account automation. For that reason,
do not target Kerit for the Telegram userbot. See `KERIT.md` §2.

### 4.13 Testing (Option B)
- Unit: reuse existing test patterns; add `tests/test_service_handlers.py`
  covering handle_message/handle_album with mocked client, including
  restricted fallback, caption truncation, ad/GIF skip, dedupe.
- Integration (manual, needs live session): post a message in a source →
  confirm destination within 2 s; restart host → confirm catch-up covers
  messages posted during downtime; flood-wait simulation.
- Regression: run the full existing suite `python -m pytest -q` after any
  shared-module extraction; must stay 140+ green.

### 4.14 Risks & mitigations (Option B)
- **Session exclusivity.** Two runtimes with the same session →
  `AuthKeyDuplicatedError`. Mitigation: single owner; if both needed, use
  separate accounts or run mutually exclusively (§4.2).
- **Host free tier limits.** 256 MB RAM; media re-upload peaks. Mitigation:
  20 MB cap already; add a concurrency semaphore (max 2 in-flight downloads)
  in the host.
- **Wispbyte logout cadence.** If Wispbyte is the chosen host, remember the
  14-day login/check-in requirement. Mitigation: ensure the panel/server remains
  reachable on that cadence, or pick a different candidate.
- **Host disappears / changes terms.** Free tiers can be discontinued.
  Mitigation: keep Option A cron pinger as fallback (function stays deployable);
  document migration to another free host (FadeHost/HeavenCloud/Wispbyte) — same
  code, different deploy.
- **State divergence.** If host and function both run, cursors conflict.
  Mitigation: single owner; disable function schedule when host is primary.
- **No persistent disk on some hosts.** Use `SESSION_STRING` env var to avoid
  file dependency entirely (recommended). Where a host does provide persistent
  disk, it can be used for a local session file or local state file if desired.

---

## 5. Shared concerns (both options)

1. **Session rotation.** If the account is used elsewhere, Telegram invalidates
   the session. Keep the session exclusive to whichever runtime is primary.
2. **Flood waits.** Both runtimes must halt gracefully on `FloodWaitError` and
   resume. The function already does; the host must sleep `exc.seconds`.
3. **Protected channels.** Only download+re-upload works; 20 MB cap.
4. **Dedup correctness.** Event mode reduces duplicate risk but restarts need
   catch-up; keep `recent` window (2000) + cursor gate.
5. **Observability.** Keep Appwrite DB logging so the Relayroom dashboard
   reflects both runtimes; tag log rows with a `runtime` field if schema allows
   (schema change → defer; instead use `function_name` value
   `telegram_copier_realtime_v1` for host rows, no schema change).

---

## 6. Phased implementation plan (todos)

Phase 0 — Plan (this file) ✅
- [x] Create `PLAN_ENHANCEMENT_REALTIME.md`.

Phase 1 — Option A (target: 1 day)
- [ ] Set live-mode variables in Appwrite console.
- [ ] Create cron-job.org job per §3.3.
- [ ] Test run + verify destination within 2 min.
- [ ] Enable email alerts; add UptimeRobot backup (optional).
- [ ] Update `README.md`, `COPY.md`, `AGENTS.md` with cron-pinger section.
- [ ] (1b, conditional) Add run-in-progress guard if overlaps observed.
- [ ] Monitor for 48 h; record latency in COPY.md.

Phase 2 — Option B scaffold (target: 2–3 days)
- [ ] Create `service/` package with main/config/handlers/state/health.
- [ ] Wire shared imports via PYTHONPATH (no duplication).
- [ ] Implement startup catch-up fetch per source.
- [ ] Implement health endpoint.
- [ ] Add `tests/test_service_handlers.py`.
- [ ] Run full suite; confirm 140+ green.

Phase 3 — Option B deploy (target: 1 day)
- [ ] Generate new session for host (or decide migration, §4.2).
- [ ] Deploy to the chosen free host (not Kerit Cloud); verify `/health`.
- [ ] Uptime monitor.
- [ ] Parallel run: host + function both active but function schedule set to
      a long interval; compare counters for 48 h.
- [ ] If clean, disable function schedule (keep function for date/backfill/manual).

Phase 4 — Consolidate (target: 0.5 day)
- [ ] Update `appwrite.json` interval (or disable schedule) — user decision.
- [ ] Update docs: mark Option A as fallback, Option B as primary.
- [ ] Add rollback procedure to this plan (§7).

---

## 7. Rollback

- **Option A rollback:** delete/disable the cron-job.org job. Function reverts
  to hourly schedule; no code change. Instant.
- **Option B rollback:** stop the host (host panel → stop). Re-enable function
  schedule (`interval: 60`) and redeploy if changed. Host session can be revoked
  in Telegram (Settings → Devices). State in Appwrite is shared, so no data loss.
- **Shared-module extraction rollback:** if extraction breaks imports, revert
  the import-path change; the function's own copy of the logic (still in
  `main.py`) remains authoritative until extraction is removed.

---

## 8. Open decisions for the user

1. **Session strategy for Option B** (§4.2): separate account for the host, or
   migrate fully and run function/host mutually exclusively?
   Recommended: migrate fully (one session, one owner).
2. **State backend for host** (§4.5): Appwrite reuse (dashboard works) vs
   local file (simpler/offline). Recommended: Appwrite reuse.
3. **Pinger interval** (§3.3): 1 min (lowest latency, more executions) vs
   5 min (cheaper quota). Recommended: 5 min initially, drop to 1 min if needed.
4. **Keep Option A after Option B ships?** Recommended: yes, as dead-man's switch.
5. **Disable function schedule when B is primary?** Recommended: yes, but keep
   function deployed for date-mode/backfill/manual.

---

## 9. Effort & risk summary

| Phase | Effort | Risk | Reversible? |
|---|---|---|---|
| 1 (Option A) | ~1 h | low (overlapping runs) | yes, instant |
| 2 (Option B scaffold) | 2–3 days | medium (shared imports, tests) | yes, revert commits |
| 3 (Option B deploy) | 1 day | medium (session, host terms) | yes, stop host |
| 4 (consolidate) | 0.5 day | low | yes |

Total: ~4–5 days of focused work for true real-time, with Option A delivering
most of the benefit in ~1 hour.

---

## 10. Out of scope (explicitly not doing)

- Bot API webhooks (Option C) — infeasible (no bot admin in sources).
- Paid hosting of any kind.
- Collection schema changes (no new attributes; host rows reuse `function_name`
  with value `telegram_copier_realtime_v1`).
- Rewriting the sanitization/filter logic — reuse, don't duplicate.
- Changing the 20 MB protected-media cap.
- Touching the frontend (Relayroom) — it already reads Appwrite state/logs.

---

*Plan only. Implementation begins after user confirms decisions in §8.
Build baseline: `2026-11-15-auto-continue-v6`. Nothing committed, pushed, or deployed.*