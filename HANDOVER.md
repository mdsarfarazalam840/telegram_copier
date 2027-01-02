# HANDOVER — Telegram Copier

**Last updated:** 2026-12-14
**Read this first if you are picking the project up cold.** It records what changed in the last
working session, what is verified, what is still open, and the exact commands to reproduce.

Companion docs: `AGENTS.md` (behaviour + env contract), `RESEARCH_SERVERLESS_HOSTING.md`
(hosting + platform research), `KERIT.md` (persistent-userbot deployment), `PLAN_ENHANCEMENT_REALTIME.md`
(latency plan).

---

## 1. State of the repo right now

Working tree (not committed yet):

```
 M AGENTS.md
 M README.md
 M appwrite/functions/webhook/src/main.py
 M generate_session_string.py
 M main.py
 M tests/test_appwrite_webhook.py
?? KERIT.md
?? PLAN_ENHANCEMENT_REALTIME.md
?? RESEARCH_SERVERLESS_HOSTING.md
?? export_string_session.py
?? service/
?? tests/test_service_handlers.py
```

- `README.md`, `generate_session_string.py`, `main.py`, `AGENTS.md` (partly) and `tests/` carried
  earlier uncommitted work from before this session. Only the items in §2 are from this session.
- **Nothing has been deployed.** Production is still running whatever was pushed last
  (`appwrite push functions` has NOT been run).

Test status in this workspace:

```
python -m pytest -q            -> 140 passed, 12 failed
```

- `140 passed` = 133 baseline + 7 new batching tests.
- The `12 failed` are **pre-existing and unrelated**: all of `tests/test_main.py`, all
  `AttributeError: module 'main' has no attribute ...` — they test the old root `main.py` API that
  now just delegates to `service.main`. Dead tests. Safe to delete or rewrite (see §6).

---

## 2. What was built in the last session — copy batching

**Why:** the copier delivered one API call per message (download + re-upload). Copying a 250-message
chunk cost 250 calls and hit `FLOOD_WAIT` far earlier than Telegram's own clients do. Telegram's own
"copy" (what the mobile app does when you select hundreds of messages) is
`messages.forwardMessages(drop_author=True)`, which takes **up to 100 IDs per call**.

**What was added** (`appwrite/functions/webhook/src/main.py`):

| Symbol | Purpose |
| --- | --- |
| `_copy_batch_size()` | Reads `COPY_BATCH_SIZE` (default `100`, clamped `1..100`; `1` disables batching) |
| `_batch_copy_eligible(msg)` | Only "clean" messages qualify: no album (`grouped_id`), no GIF, no ad/copyright hit, and `_sanitize_message_text(text) == text` |
| `_CopyBatchQueue` | Buffers consecutive eligible IDs; `wants()`/`add()`/`flush()`; only active in `COPY_MODE=copy` and only for clients exposing `forward_messages` |
| `_deliver_copy_batch()` | One `forward_messages(drop_author=True)` per ≤100 IDs; returns `(copied, skipped, handled, halt)` and **never raises** `FloodHalt` (caller raises it where the flood handler lives) |

**Wired into all four delivery phases:**

1. `_copy_source_messages` — hourly live path
2. `_run_backfill_phase` — resumable backfill
3. `_run_date_phase` — `COPY_DATE` one-day replay
4. `_run_full_copy_phase` — `COPY_ALL` full-history walk

Ordering rule everywhere: a non-batchable item (album / GIF / blocked / sanitized) **flushes the
buffer first**, so a batch never overtakes an earlier message. Anything still buffered is flushed
before the cursor advances, so nothing is silently skipped.

**Degradation:** any batch failure (forward-restricted source, invalid ID, client without
`forward_messages`) falls back to the established per-message path **for that chunk only**.
`FloodWaitError` becomes a normal `FloodHalt` with partial counts.

**Verified end to end** (ad-hoc runs against the real module with fakes, 250 clean messages each):

```
live       -> forward_messages calls [100, 100, 50]   copied=250
backfill   -> forward_messages calls [100, 100, 50]   copied=250
date       -> forward_messages calls [100, 100, 50]   copied=250
copy-all   -> forward_messages calls [100, 100, 50]   copied=250
```

**Behaviour note:** `drop_author=True` is a server-side copy — same text/media, no "Forwarded from"
header, reuses the original file reference instead of re-uploading. On channels with forwarding
restricted it fails and that chunk falls back to the old re-upload path.

**Tests added** (`tests/test_appwrite_webhook.py`, 7 total):
`test_copy_batch_size_defaults_and_clamps`,
`test_batch_copy_eligible_excludes_albums_gifs_ads_and_sanitized`,
`test_deliver_copy_batch_uses_one_call_per_100_ids`,
`test_deliver_copy_batch_falls_back_per_message_when_forwards_restricted`,
`test_copy_batch_queue_disabled_for_clients_without_forward_support`,
`test_copy_batch_queue_respects_copy_mode`,
`test_date_phase_batches_clean_messages`.

**Rollback:** set `COPY_BATCH_SIZE=1` in the function environment and redeploy. Batching turns off;
per-message behaviour is byte-for-byte the old path. No state migration is involved.

---

## 3. Decisions already made — do not re-litigate without new evidence

| Question | Decision | Reason (short) |
| --- | --- | --- |
| Add mobile device identity (`device_model` = Android, `app_version` = Telegram Android)? | **No** | Zero functional gain (the 100-ID cap is server-side for every client); it is a detectable mismatch against a non-official `api_id`; and "claims a phone + Appwrite datacenter IP + never moves" is a worse anti-abuse profile than Telethon's honest identity. The session is the irreplaceable asset. |
| Deploy the copier to **Telegram Serverless** (`core.telegram.org/bots/serverless`)? | **No — impossible for this job** | It runs a **bot** in JS/V8. The Bot API cannot read channel history and cannot see a channel the bot was not added to by that channel's admin. Only path: if you *admin* the sources, ~300–500 lines of JS would replace this whole pipeline (see `RESEARCH_SERVERLESS_HOSTING.md` §7). |
| True real-time on **Appwrite Functions**? | **Not possible; near-real-time is** | A function dies at timeout. Options researched: chained listener hand-off (~1–3 s, 24/7 compute, needs a DB lease, never overlap invocations → `AuthKeyDuplicatedError`), fast self-chained poll (≤60 s), external cron (≤5 min), or a free VM running `service/` (sub-second). Recommendation stays: external cron now, VM if seconds matter. |
| Keep batching in `_deliver_group`'s album branch? | **No** | Albums are capped at 10 by Telegram; no throughput gain. |

---

## 4. Open work — start here tomorrow

1. **Deploy the batching change.** `appwrite push functions` from the repo root. Nothing is live yet.
2. **Post-deploy check.** Run one manual execution, read the log line:
   - `copied` should match what it was before for the same source set,
   - `flood_wait_seconds` should be absent/0,
   - the run should finish noticeably faster on multi-hundred-message chunks,
   - skip counters (`skipped_blocked_ad`, `skipped_blocked_gif`, `skipped_duplicate_recent`,
     `skipped_cursor_gate`) unchanged.
3. **Smoke-test a restricted source.** Confirm one forward-restricted channel still copies (that is
   the per-chunk fallback firing) — `source_errors` should stay empty.
4. **Decide about `tests/test_main.py`** (12 stale failures). Delete, or rewrite against
   `service.main`. Until then, run pytest with `--ignore=tests/test_main.py` so real failures are visible.
5. **Latency, if it matters:** add the free external cron (5 min) per `PLAN_ENHANCEMENT_REALTIME.md` §3,
   or the VM path (`KERIT.md`) for sub-second. Nothing here needs code changes to try the cron.
6. **Optional, only if you want seconds on Appwrite:** implement the chained-listener design
   (lease row + heartbeat + no-overlap rule + catch-up-by-ID). Spec is in
   `RESEARCH_SERVERLESS_HOSTING.md` §7 / `PLAN_ENHANCEMENT_REALTIME.md`; no code written.

---

## 5. How to run things in this workspace

The local `venv/` is broken (its interpreter points at a Windows Store Python that no longer resolves)
and `pyreadline` on py3.13 crashes pytest at import. Workaround that works here:

```bash
cd /f/telegram-cp/telegram_copier
py -3 -c "import sys,types; sys.modules['readline']=types.ModuleType('readline'); \
  import pytest; sys.exit(pytest.main(['-q','-p','no:cacheprovider','-p','no:debugging','--ignore=tests/test_main.py']))"
```

Fixing it properly (recommended): `py -3 -m pip uninstall pyreadline3 pyreadline`, recreate `venv`
with `py -3 -m venv venv`, then `./venv/Scripts/python -m pip install -r requirements.txt -r requirements-dev.txt`.

Other commands:

```bash
appwrite push functions          # deploy (not run yet for batching)
python run_now.py                # fire one run locally
python generate_session_string.py  # new SESSION_STRING (one runtime per session only!)
```

---

## 5b. Dependency security (2026-12-14)

Open Dependabot alert #3 — `GHSA-37g9-w4hg-h9qr` / `CVE-2026-140009`, high (CVSS 7.5):
`ws < 8.23.0` buffers automatic pong frames without bound, so a peer that floods Ping frames without
reading the socket can exhaust memory. Path: `frontend` → `appwrite@29.1.0` → `mqtt@5.15.2` → `ws@8.22.0`.

Fixed locally on branch `Dev` (commit `fix(deps): pin ws to 8.23.2`, rebased onto `origin/main`):

- `frontend/package.json` gained `"overrides": { "ws": "8.23.2" }` so future installs stay patched
- `frontend/package-lock.json` refreshed — **only** `ws` changed (8.22.0 → 8.23.2), no other bumps
- Verified: `npm audit` → 0 vulnerabilities, `npm test` 9/9, `npm run build` OK, `npm ci` clean
- `ws`/`mqtt` are tree-shaken out of the shipped bundle (no `mqtt`/`permessage-deflate` in `dist/`), so the
  static dashboard was not exploitable; the risk was build/dev-time and supply chain

Not pushed yet. To land it: `git push origin Dev` then merge `Dev` → `main` (or `git push origin Dev:main`,
which fast-forwards). Dependabot re-scans `main` and closes #3 automatically.

---

## 6. Housekeeping / known issues

- 12 stale tests in `tests/test_main.py` (see §2). They add noise to CI: `.github/workflows/appwrite-ci-cd.yml`
  runs `python -m pytest -q`, so the pipeline is currently red for reasons unrelated to product code.
- CI also publishes a Docker image to `ajaysin/telegram-copier` on merges to `main`.
- `.env` in the repo root is local-only; never commit real secrets. Appwrite env vars are the live config.
- `AGENTS.md` is the canonical behaviour/env contract — it was updated with `COPY_BATCH_SIZE` and the
  batching entry in "Recent Fixes". Keep it current; it is what the next agent reads first.

---

## 6b. Local tooling + session status (added 2026-12-14, later in the day)

Two new local scripts (both read-only by default, neither is deployed):

| Script | What it does |
| --- | --- |
| `list_channels.py` | Lists every channel/supergroup/group the account can see with IDs, participants, `noforwards` flag, admin/creator flags. Writes `channels.json` + `channels.csv` (both git-ignored) and prints a ready `SOURCE_CHANNEL_IDS=...` line. Flags: `--broadcast-only`, `--min-participants`, `--include-users`, `--session-string`. |
| `test_batch_local.py` | Local test of the new batching against real data. **Dry run by default**: fetches N messages per source and prints the exact `forwardMessages` call plan plus why each message was excluded. `--copy-to <test_channel_id>` really copies (refuses if the id equals `DESTINATION_CHANNEL_ID`). |

Both accept `--session-string` or read `SESSION_STRING` from `.env`.

**BLOCKER found: the local `.session` file is dead.** `telegram_copier.session` exists (139 KB, DC 1,
auth key present) but `client.get_me()` returns `None` and `is_user_authorized()` is `False` — Telegram
answers with an empty account, i.e. the login was logged out/revoked. Consequences:

- Channel listing and any local test need a **fresh login** first:
  `python generate_session_string.py --qr` (scan the QR from the phone; no SMS needed).
- If the deployed function's `SESSION_STRING` was exported from this same dead file, **the deployment is
  dead too** — regenerate before the next `appwrite push functions` / manual run.
- Use **two separate logins** (two QR scans) if you want both local testing and Appwrite live at the same
  time: one string for local scripts, one for the function. Same session in two runtimes risks
  `AuthKeyDuplicatedError`, which kills the key permanently.

**Update (same day, later):** login is done (`SESSION_STRING` in `.env`, account id 9155011335 / @itsmevboss) and
both scripts are verified against real data. Three bugs were found and fixed in them:

1. `--limit 0` was passed straight to `iter_dialogs(limit=0)`, which Telethon reads as *zero* dialogs →
   empty `channels.json`/`channels.csv`. Now `0` means "all" (`None`).
2. The table print crashed on Windows cp1252 for any channel title with an emoji (`🦊`), aborting before
   the files were written. Both streams are now reconfigured to UTF-8 with `errors="replace"`.
3. `--sources -100123` was parsed as a flag (argparse). Values are now merged into `--sources=...`.

Verified output: **117 dialogs scanned → 103 entries** (83 channels, 19 supergroups, 1 group,
45 private/no-username), `channels.json` + `channels.csv` written with 103 rows.

Dry run on 3 real channels (253 messages): `planned_calls=16` instead of 253 per-message calls.
Album-heavy channels fragment into small batches (`[2,1,2,1,14,22,15,...]`) because every album
flushes the buffer — expected, albums stay on the `send_file` path. Clean channels batch perfectly
(`[100,20]`).

**Chunk pacing + 1-minute cadence (added same day):**

- Delivery now paces itself: `COPY_BATCH_PAUSE_SECONDS` (default `1.0 s`) between copy calls, and a
  `FLOOD_WAIT` up to `FLOOD_SLEEP_MAX_SECONDS` (default `0`) is slept and retried
  (`FLOOD_RETRY_ATTEMPTS`, default 2) instead of halting. Longer waits still halt the run.
  Real-data cost on 253 messages: 16 calls → ~13 s of pauses.
- **1-minute cadence is not possible on the Appwrite schedule** (platform floor is 60 minutes on this
  plan). Use an external cron (cron-job.org etc.) hitting the function every 60 s and set:
  `RUN_CADENCE_SECONDS=60` (budget auto-clamps to 55 s, auto-continue switches itself off so the cron and
  a chain can never overlap) + `AUTO_CONTINUE=0`. Then the Appwrite schedule stays hourly as the
  dead-man's switch.
- Self-chaining instead of a cron would need 24/7 compute on the free tier — the abuse pattern Appwrite
  called out when it cut free functions to 2 in Jan 2026. A free VM running `service/` is the honest way
  to get sub-minute latency.

---

## 6c. GitHub Actions runtime (private repo) — added 2026-12-14

New files: `.github/workflows/copier-loop.yml` and `run_loop_local.py`. The workflow runs the copier
**inside the runner** (no Appwrite needed; state stays in Telegram Saved Messages, so it shares the
existing checkpoint).

### Why hourly, and why not a long-lived job (corrected math)

Actions bills **per minute of wall clock** on private repos, and the Free plan gives
**2,000 min/month (~67 min/day)**:

| Cadence | Jobs/day | Minutes/month | Free? |
| --- | --- | --- | --- |
| every 5 min | 288 | ~12,960 | over (billed) |
| every 15 min | 96 | ~4,320 | over |
| every 30 min | 48 | ~2,160 | over |
| **hourly (`17 * * * *`)** | 24 | **~1,440** | fits |

A job that stays alive for hours costs exactly the minutes it runs, so one long job does **not**
save anything versus many short ones (only job rounding makes short jobs slightly worse). Continuous
polling = 1,440 min/day = ~43,200 min/month, i.e. ~$330 at $0.008/min, whichever way it is sliced.

Therefore: **hourly**: is the free cadence on a private repo. For genuine near-real-time you need
either a **public repo** (Actions minutes unlimited and free → `*/5` is fine) or a **free VM**
(`service/`, sub-second). The workflow file carries both numbers in comments.

### API calls per run (the real optimisation)

`PEER_DIALOGS_PRESCAN=1` adds **one** `messages.getPeerDialogs` call that returns the newest message id
for every source, so unchanged channels are skipped entirely:

| Run with 74 sources, nothing new | Calls |
| --- | --- |
| before | load state + prime dialogs + 74 × `iter_messages` + save ≈ **79** |
| after | load state + prime dialogs + 1 prescan + save ≈ **6** |

Verified against real Telegram: for 4 sources the prescan returned exactly the same ids as
`get_messages(limit=1)` on each (16944 / 1004 / 93 / 2779 — all matched). Result metric
`sources_unchanged` reports how many were skipped.

### Verified end to end (2026-12-14, real run on GitHub)

Proven on the hosted runner, not locally: a message posted by a public news channel was copied into the
production destination (`-100XXXXXXXXXX`, message 744898, `forwarded=NO`, text matched).

| Run | Log |
| --- | --- |
| cold run (no state) | `copied=0 fetched=0 sources_unchanged=1 state_saved=1` |
| second run | `sources_unchanged=17` |
| 5-minute loop (6 iterations) | all `sources_unchanged=17 copied=0 state_saved=1 source_errors_count=0` |
| forced single-source copy | `copied=1 fetched=1` -> message appeared in destination |

Idle iteration cost with 17 sources: prescan (1) + state read (1-2) + state write (1) = **3-4 API calls**
(a full fetch of every source would be 17+).

**Three bugs the live test exposed and fixed:**

1. **No state on the runner.** No `APPWRITE_*` env there and the Telegram state fallback is off by
   default, so `_load_state` returned `{}` and `_save_state` returned False: no cursor, no dedupe
   window, and the same lookback window would be re-copied every 60 s. Fixed with
   `ENABLE_TELEGRAM_STATE_FALLBACK: "1"` in the workflow (state now lives in Saved Messages,
   message id 800 during the test).
2. **Idle sources never got a cursor.** A source with `last_id=0` was re-fetched forever because the
   prescan skip needs a cursor. When the lookback window is empty the run now stores the prescan's
   latest id (`status: caught_up`), so the next run skips it.
3. **No way to test without touching production.** `workflow_dispatch` gained `source_ids`,
   `destination_id`, `lookback_minutes`, `force_full_copy` overrides (per dispatch only).

### Must-do before enabling

1. **Stop the Appwrite function schedule** — two runtimes on one `SESSION_STRING` can trigger
   `AuthKeyDuplicatedError`, which permanently kills the session.
2. Add repo secrets: `API_ID`, `API_HASH`, `SESSION_STRING`, `SOURCE_CHANNEL_IDS`,
   `SOURCE_CHANNEL_USERNAMES` (optional), `DESTINATION_CHANNEL_ID`.
3. If you want free minutes: make the repo public again (Actions minutes are unlimited and free on
   public repos) — a `*/5` cron is then affordable. Private = the 1,400 min/month loop above.

---

Resume order: create a private test channel → `test_batch_local.py --copy-to -100XXXX --limit 50`
(real copy) → update `.env` `SOURCE_CHANNEL_ID(S)` from `channels.json` → then §4 item 1
(`appwrite push functions`).

---

## 6d. Going public (pre-audited 2026-12-14)

**Why it helps:** Actions minutes are unlimited and free on public repos, which is the only way to
get a 5-minute cadence for $0. Private repos are stuck at hourly (~1,440 of the 2,000 free minutes).

### Audit result (done)

- `git log --all --name-only`: **no** `.env`, `*.session`, `channels.json/csv`, key or credential file
  has ever been committed.
- Full-history grep for `SESSION_STRING=`, `API_HASH=`, `ghp_/gho_`, `sk-`, `xox*`: only the fake
  placeholder `API_HASH=0123456789abcdef0123456789abcdef` in `README.md`.
- Scrub done: `INDEXES.md` had a real source id in a logged error, now `-100XXXXXXXXXX`.
- Secrets (`API_ID`, `API_HASH`, `SESSION_STRING`, `SOURCE_CHANNEL_IDS`, `DESTINATION_CHANNEL_ID`)
  live only in GitHub Secrets. Workflow logs mask them (`dest=***`), so published logs leak nothing.
- Forks never receive secrets, so a public copy cannot copy your channels.

### Steps to flip

```bash
gh repo edit mdsarfarazalam840/telegram_copier   --visibility public --accept-visibility-change-consequences
```

Then in `.github/workflows/copier-loop.yml`:

1. `cron: "17 * * * *"` -> `cron: "*/5 * * * *"`
2. `LOOP_MAX_SECONDS: ${{ github.event.inputs.loop_seconds || '60' }}` -> `|| '0'`
   (one pass per tick; a longer poll is pointless when a tick comes every 5 minutes)

### Public-repo caveats

- **Scheduled workflows are disabled after 60 days without repository activity.** Commit something
  small at least every couple of months (a docs tweak works), or re-enable from the Actions tab.
- Actions logs become public. Run output currently prints only counts and `dest=***`.
- A secret committed by accident is instantly public and must be treated as burnt: rotate it
  (`SESSION_STRING` = new QR login, then update the secret).

---

- **Telegram 5xx on bulk copies (`WorkerBusyTooLongRetryError`)**: Telegram answers 5xx when one
  `ForwardMessages` call is too heavy; Telethon logs "Telegram is having internal issues" and
  retries 5x with a 2 s pause before raising. Tuning that fixed it: `COPY_BATCH_SIZE=10`,
  `COPY_BATCH_PAUSE_SECONDS=2`, `RUN_TIME_BUDGET_SECONDS=180` with `RUN_CADENCE_SECONDS=300`
  (the old 50 s budget got eaten by retries -> `partial=1`). In code, a 5xx on a multi-message
  chunk now **splits the chunk in half** and retries the halves (down to single ids) instead of
  dropping the whole chunk to per-message re-upload; only non-transient errors
  (forward-restricted chat, invalid ids) use the per-message path.

### Runtime cadence (GitHub Actions, public repo)

- Repo is **public**, so Actions minutes are free/unlimited.
- **The `schedule` trigger does not work in this repo.** Measured: zero scheduled
  runs in the 8 hours after `*/5 * * * *` was registered, with the cron on the
  default branch, Actions enabled, the workflow `active`, and the repo neither a
  fork nor archived. GitHub silently drops high-frequency crons under load.
- So the copier keeps itself alive: each job polls every `LOOP_INTERVAL_SECONDS=300`
  for `LOOP_MAX_SECONDS=18000` (5 h, safely under the 6 h job cap), then the
  **Chain the next run** step dispatches the next job through the Actions API
  (`permissions: actions: write`). `if: always()`, so a failed copy step cannot
  end the pipeline, and a dispatch failure fails the job so it is visible.
- `concurrency: copier-session` (no cancel) keeps exactly one copier active; the
  chain step skips dispatching when a run is already queued or in progress, so
  the chain never stacks.
- The **watchdog** (`copier-watchdog.yml` + `watchdog_supervisor.py`) is the safety net and
  runs as a 5-hour supervisor that re-checks the copier every 60 s (`CHECK_INTERVAL_SECONDS`),
  so a missing chain handoff is fixed within a minute instead of waiting for cron jitter.
  It classifies the copier as RUNNING / QUEUED / JUST_DONE / HUNG (in_progress >330 min ->
  cancel) / STUCK (queued >15 min -> cancel) / STALE (nothing active -> dispatch), plus
  disabled_inactivity (re-enable) vs disabled_manually (leave alone). It does NOT use
  `workflow_run`: measured in this repo, GitHub suppresses workflow_run for runs dispatched
  with GITHUB_TOKEN. There is **no cron**: a cron firing during the 5-hour run cancelled the
  running supervisor every 3 h (`cancel-in-progress: true`) and filled the history with
  `cancelled` runs. Instead the supervisor chains the next one when its 5 h budget ends
  (`watchdog done: checks=301` is the normal finishing line), the copier's chain step starts
  a watchdog if none is alive (mutual keep-alive), `cancel-in-progress` is **false** so the
  hand-off waits a few seconds instead of cancelling, and the chain step is `!cancelled()`
  so a cancelled run never starts another.
- There is **no cron** anymore: an hourly schedule fired while the 5-hour job was running and GitHub queued it as a `pending` run (visible for hours, duplicated the chain). The chain step is the only trigger: each finished job dispatches the next, so exactly one copier runs and its successor appears only after it completes. To re-seed after a break, dispatch manually (`gh workflow run copier-loop.yml`).
- A manual dispatch defaults to `loop_seconds=0` (single pass) and still re-arms
  the chain afterwards.
- Measured API cost on the live account, 16 sources, one idle pass: **13 RPC calls**
  (2 GetDialogs for entity resolution, 1 GetPeerDialogs prescan, 1 state search,
  3 state saves, connect handshake). Copying adds **1 GetHistory per source with news
  and 1 ForwardMessages per 100 messages**, so 250 messages cost ~7 calls instead of 250.

## 7. Env vars touched by this session

| Var | Default | Meaning |
| --- | --- | --- |
| `COPY_BATCH_SIZE` | `100` | IDs per copy call (`messages.forwardMessages` accepts ≤100). `1` disables batching. |
| `COPY_BATCH_PAUSE_SECONDS` | `1.0` | Pause between two copy calls (0–10). This is what keeps a bulk forward from bursting into FLOOD_WAIT; the app also paces instead of firing. |
| `FLOOD_SLEEP_MAX_SECONDS` | `0` | A `FLOOD_WAIT` up to this many seconds is ridden out (sleep + retry the same chunk) instead of halting the run. `0` = always halt (old behaviour). |
| `FLOOD_RETRY_ATTEMPTS` | `2` | How many times one chunk may be retried after a short flood wait (0–5). |
| `STATE_CHECKPOINT_SECONDS` | `20` | Minimum gap between mid-run state saves. The cursor is persisted as it advances, so a run that dies halfway (job timeout, crash, OOM) resumes from the last checkpoint instead of re-copying the window. `0` = save after every delivery group (safest, more API calls). |
| `ENABLE_TELEGRAM_STATE_FALLBACK` | `0` | Must be `1` on any runtime without `APPWRITE_*` (GitHub Actions). Without it the checkpoint is neither loaded nor saved, so every run re-copies the window. |
| `PEER_DIALOGS_PRESCAN` | `1` | One `messages.getPeerDialogs` call returns the latest message id per source, so idle sources cost **no** history fetch. `0` restores one `iter_messages` per source (old behaviour). |
| `RUN_CADENCE_SECONDS` | `0` | Set to the external-cron period (e.g. `60`) when a cron pings this function every N seconds. Clamps `RUN_TIME_BUDGET_SECONDS` to `cadence - 5` so a run can never overlap the next tick, and disables auto-continue (chaining would create that same overlap). |

### Dead / revoked session handling (2026-12-30 incident)

The Telegram user session was revoked by Telegram at ~14:20 UTC on 2026-12-30. The copier
then looped `SESSION_STRING is not authorized` 61 times per 5-hour run for two days and the
workflow still showed green because the exit code needed `failures >= runs`. Fixes:

- `SessionAuthError` (subclass of `RuntimeError`) is raised by `_run_once` for
  `AuthKeyDuplicatedError` and an unauthorized session.
- `run_loop_local.py` catches it, prints an `::error::` annotation, writes `copier_fatal=1`
  to `$GITHUB_ENV`, aborts the loop at once and exits 1. The chain step in
  `copier-loop.yml` skips chaining when `copier_fatal=1`, so a revoked session does not
  spawn a new failing run every 5 seconds.
- Exit code is now 1 when at least half of the passes fail (it used to be green whenever a
  few early passes succeeded).
- The watchdog has a circuit breaker: 3 consecutive completed runs that failed in under
  `SHORT_FAILURE_MINUTES=10` -> `BROKEN`, no dispatch for `BROKEN_COOLDOWN_MINUTES=30`, plus
  an `::error::` line. After the cooldown it retries once (so fixing the secret and waiting
  is enough; a manual dispatch works too).
- Rotating the session: `python generate_session_string.py --qr` (scan the QR in Telegram),
  then `gh secret set SESSION_STRING -R mdsarfarazalam840/telegram_copier`, then
  `gh workflow run copier-loop.yml -f loop_seconds=18000`. Never run local scripts with the
  same SESSION_STRING while the Actions copier is connected.

### Partial forward results + gentle pacing (2027-01-02)

`client.forward_messages` returns one entry per id: the Message, or `None` when Telegram gave
no mapping (deleted source id, or a partial result after `WORKER_BUSY_TOO_LONG_RETRY`
retries). The batch path counted the whole chunk as copied, so those ids were marked handled
and the cursor moved past them. Now `_forward_chunk_verified` splits the result into
forwarded/missing, retries the missing ids once, logs
`forward: N of M not confirmed by Telegram (deleted/invalid)` and counts unconfirmed ids as
skipped (still handled, so the cursor does not stall). Stub clients returning `[]` are treated
as "all copied".

Telethon's own mapping warning (a multi-KB dump per partial batch) is silenced in
`run_loop_local.py` via the `telethon.client.messageparse` logger; the concise line above
replaces it.

Pacing lowered for Telegram-safety: `COPY_BATCH_SIZE=5`, `COPY_BATCH_PAUSE_SECONDS=3`
(worth ~1.5 messages/s while a backlog drains, far below normal client behaviour).

### Anti-flood limits (2027-01-02 evening)

The backlog drain flooded: a pass fetched up to 5000 messages per source (50 GetHistory calls)
and forwarded ~250 of them, every 5 minutes, and a 531 s flood wait was slept only 300 s, so it
retried too early.

- `LIVE_FETCH_CEILING` env, default **200** per source per pass (upper bound 5000) - the
  cursor still drains a backlog over several passes.
- `MAX_COPIES_PER_PASS` env, default **60** across all sources per pass (`0` = off). With the
  5-minute cadence that is <= ~12 messages/min, a busy-normal channel pace. Hitting the cap
  sets `partial=1` and the next pass resumes from the checkpointed cursor.
- `run_loop_local.py` now sleeps the **whole** flood wait Telegram asks for (capped at 900 s)
  plus 10 s margin, instead of `min(wait, 300)`.
- workflow: `MAX_COPIES_PER_PASS=60`, `LIVE_FETCH_CEILING=200`, `COPY_BATCH_SIZE=5`,
  `COPY_BATCH_PAUSE_SECONDS=3`.

### Live-first copy + hardening (2027-01-02)

- **Live-first block.** While a backlog exists the drain is oldest-first; a second,
  newest-first pass copies brand-new posts immediately so today's messages never wait
  behind it. Per source the state keeps `front_floor`/`front_id` (the range already
  copied from the top). The drain ignores ids >= `front_floor` and merges back into
  `last_id` when it reaches the block (`_run_live_front_for_source`,
  `_get_source_front`, `_set_source_front`). It runs only when the prescan shows
  `latest_id > last_id`, so it costs no extra API call otherwise. New metric in the
  run line: `live_front_copied`.
- **`pending_estimate`** now counts only the real backlog: `(front_floor - 1) - last_id`
  plus arrivals above `front_id`.
- **Supply chain:** all `uses:` pinned to commit SHAs; `requirements*.txt` hash-pinned
  with `pip --require-hashes`; `SECURITY.md` documents the threat model. Repo default
  `GITHUB_TOKEN` permissions are read-only.

### Copied-items feed + Copy Desk UI (2027-01-02 night)

- The copier now records what it copied (`_collect_feed_items`) and `run_loop_local.py`
  publishes `feed.json` to the `copier-feed` branch via the GitHub contents API (needs
  `contents: write` on the copier workflow; `GH_TOKEN` + `REPO` are in the copy step env).
  The file holds `stats` (`copied`, `live_front_copied`, `pending_estimate`,
  `sources_unchanged`) plus up to 300 newest copied items `{at, source, source_id, id,
  kind, preview}`.
- `frontend/` was rewritten as **Copy Desk**: reads only the feed + the public Actions
  API (repo + optional read-only token in localStorage). Design: ink/parchment, vermilion
  signal, Instrument Serif + JetBrains Mono, hairline rules, editorial ledger rows.
  Appwrite and three.js dependencies removed; `vite` 8.4.6, `ws` override 8.23.4
  (0 known vulnerabilities; the ws alerts disappeared with appwrite/mqtt).
- Tests: `npm test` (node --test, lib.js) and `npm run test:browser` (playwright, mocked
  feed/runs) both green; python suite still 205.

### GitHub Pages (2027-01-02)

- `.github/workflows/pages.yml` builds `frontend/` (`npm ci`, `npm test`, `npm run build`)
  and deploys it with the official Pages actions on every push to `main` that touches
  `frontend/**`, or on manual dispatch. `frontend/vite.config.js` sets `base: './'` so the
  build works under the project sub-path.
- Pages was enabled with `build_type: workflow`.
- Live: https://mdsarfarazalam840.github.io/telegram_copier/ (the account's Pages custom
  domain also serves it: https://mdsaifedu.eu.cc/telegram_copier/).
- Data stays live without redeploys: the page polls `copier-feed/feed.json` (updated by
  every copier pass) and the public Actions runs API. HTTPS enforcement on the custom
  domain is pending a certificate (the github.io URL is already HTTPS).
