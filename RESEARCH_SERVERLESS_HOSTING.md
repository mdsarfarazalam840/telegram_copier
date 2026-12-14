# Research: "Telegram serverless" + free hosting — what it would actually take

Status: research only. **No code was rewritten.** Written 2026-12-XX after reading the
repo and re-checking provider pages (sources at the bottom).

---

## 0. TL;DR

1. **This codebase already runs serverless.** `appwrite/functions/webhook/src/main.py`
   is an Appwrite Function (Python 3.12, 300 s timeout, hourly schedule) that opens a
   Telethon **user session**, fetches, copies, closes. That is MTProto-on-serverless,
   and it works because the connection is **short-lived per run**.
2. **"Serverless" cannot give you real-time.** Telegram clients need a persistent TCP
   connection for updates. Workers/Lambda/Vercel/Deno cannot hold one (Telethon in
   Pyodide has no sockets); Cloudflare can hold TCP only via Durable Objects + JS.
   Real-time (Option B, `service/`) needs an **always-on process**, not a function.
3. **You are already paying $0.** Appwrite Cloud Free = 750K executions/month, 2
   functions. Hourly runs + auto-continue chains use a few thousand. The limit hurting
   you is the **60-minute minimum schedule**, not money.
4. **A rewrite buys portability and latency, not capability.** The only rewrite worth
   doing is (a) a 5-minute cron pinger (zero code) and/or (b) splitting the 4,210-line
   core into modules so it can run on Appwrite, GitHub Actions, a VM, or a laptop.
5. **Cheapest 5-minute latency, no rewrite, no VM:** a free external cron
   (cron-job.org / GitHub Actions in a public repo) hitting the Appwrite function.

---

## 1. What exists today (measured, not guessed)

| Layer | File | Lines | Role |
| --- | --- | --- | --- |
| Serverless core + Appwrite handler | `appwrite/functions/webhook/src/main.py` | **4,210** | Everything: Appwrite REST client, state compaction, filters/sanitizer, live fetch, backfill, date-copy, copy-all, delivery, forwarding fallback, auto-continue, `main(context)` |
| Persistent runtime | `service/main.py` + `handlers.py` + `state.py` + `health.py` + `config.py` | 254 + 206 + 30 + 45 + 23 | Real-time Telethon userbot; imports the core by **file path** (`importlib`), keeps Appwrite as state backend, `/health` on 8080 |
| Root shim | `main.py` | 24 | Panel hosts that run exactly `python main.py` → `service.main.main()` |
| Local config | `config.py` | 73 | dotenv-based settings for the CLI/local path |
| Session tooling | `generate_session_string.py`, `export_string_session.py` | 316 + 117 | StringSession creation/export |
| Manual trigger | `run_now.py` | 138 | Fire one run locally |
| No-op second function | `appwrite/functions/album_flush/src/main.py` | 24 | Placeholder (uses one of the 2 free function slots) |
| Tests | `tests/*.py` | 3,507 + 248 + 99 + 41 + 22 | 133 pass, **12 fail** |
| Frontend | `frontend/` (app.js, data.js, relay-core.js, appwrite*.js) | ~560 | Relayroom dashboard, reads state/logs, submits manual runs |

Deployment shape: `appwrite.json` → `interval: 60`, `timeout: 300`, 2 functions,
`executions.write` scope for self-chaining. CI: `.github/workflows/appwrite-ci-cd.yml`
(tests → Docker publish to `ajaysin/telegram-copier`).

### Structural facts that matter for a rewrite

- **One 4,210-line file** holds the Appwrite HTTP client (`_appwrite_*`, ~lines 98–500),
  business logic, and the handler. No package boundary.
- **`_copy_source_messages` alone is ~770 lines** (2829–3597). That is the single
  biggest refactor target.
- **State is triple-stored**: Appwrite collection `telegram_copier_state`
  (`state_key=global`), Telegram Saved Messages (`telegram_copier_state_v1`,
  `telegram_copier_run_v1` snapshots), and optional local JSON via `service/state.py`.
- **Runtime coupling**: `main(context)` uses Appwrite's `context.res` / logging and a
  thread executor (`_run_once_sync`) to fake sync execution.
- **Import hack**: `service/main.py` loads the core with `importlib.util.spec_from_file_location`
  — works, but it is not importable as a normal package.
- **Stale tests**: the 12 failures in `tests/test_main.py` are all
  `AttributeError: module 'main' has no attribute ...` — they test the *old* root
  `main.py` API that now delegates to `service.main`. Not a product bug; dead tests.
  (Also: the local `venv/` is broken on this machine and `pyreadline` on py3.13 breaks
  pytest unless `readline` is stubbed — a dev-environment issue only.)

---

## 2. Is "serverless MTProto" even possible? (the hard constraint)

| Runtime model | Needs a persistent TCP socket? | Verdict |
| --- | --- | --- |
| **Batch poll**: connect → `iter_messages` → send → disconnect (what you have) | No | **Works on every serverless platform.** Proven here on Appwrite. |
| **Update listener**: `events.NewMessage` / `events.Album` live (what `service/` does) | Yes, indefinitely | **Not possible** on Workers/Lambda/Vercel/Deno/Appwrite Functions. Needs an always-on container or VM. |
| Bot API webhooks instead of MTProto | No | Technically serverless-friendly, but **loses the whole point**: a bot cannot read source channels it is not an admin of, and cannot post to protected/restricted sources. Rules this out (already concluded in `PLAN_ENHANCEMENT_REALTIME.md` §10). |

Cloudflare Workers *can* open outbound TCP (`connect()` from `cloudflare:sockets`) and a
Durable Object can hold it open — that is how MTProto proxies on Workers (e.g. TWP-CF)
relay traffic. But you cannot run **Telethon** there: Python Workers is Pyodide with no
socket API, and the persistent-connection model fights the isolate lifecycle. So
"Telegram serverless" for a *user session* means **short-lived invocations only**.

Consequence: **choose latency, not vendor.**

- 5–60 minute latency → serverless function + any free cron. $0.
- Sub-second latency → free VM running `service/`. $0 but a real process.

---

## 3. Free hosting options, re-checked (Dec 2026)

### 3.1 Batch / scheduled (fits this repo as-is)

| Option | What is free | Interval floor | Catches | Fit |
| --- | --- | --- | --- | --- |
| **Appwrite Cloud Free** (current) | 750K executions/mo, 2 functions, 5 GB bandwidth, builds ≤15 min | **60 min** on the current plan | Project **pauses after 1 week of inactivity**; executions disabled if the org hits limits | ✅ zero-change baseline |
| **External cron** (cron-job.org, UptimeRobot, EasyCron) | Free tiers of 1–5 min checks | 1–5 min | Third party sees your function URL; add a shared secret | ✅ best value, 0 code |
| **GitHub Actions `schedule`** | **Unlimited** minutes on public repos; 2,000 min/mo private | **5 min** | Runs start late / are dropped under load (worst at :00); **public repos auto-disable schedules after 60 days without a commit**; job max 6 h | ✅ good, but needs a commit heartbeat or state write-back |
| Google Cloud Scheduler → Cloud Run job | 3 free jobs, Cloud Run free tier (180K vCPU-s) | 1 min | Needs a billing account + card | ✅ powerful, more setup |
| Vercel / Netlify cron | Hobby: 1 M invocations, 300 s max | 1 min (daily on Hobby for some) | Python runtime is limited; personal/non-commercial only | ⚠️ viable, awkward for Telethon |
| Cloudflare Workers cron | 100K req/day | 1 min | **No Telethon** (no sockets) | ❌ |

### 3.2 Always-on (needed only for real-time `service/`)

| Option | Free? | Notes |
| --- | --- | --- |
| **Oracle Cloud Always Free** | Yes, indefinitely | 2× AMD micro VMs + up to 2 ARM OCPUs / 12 GB. Real 24/7. **Idle instances may be reclaimed**; signup needs card verification and ARM capacity is often unavailable |
| **Google Cloud e2-micro free tier** | Yes | 1 VM in us-west1/us-central1/us-east1, 30 GB disk. Card required |
| Render (Hobby) | Free web service, 512 MB | **Sleeps after 15 min idle**, ~1 min cold start; no free background worker → unusable for a userbot |
| Koyeb Free Instance | 1 instance, 512 MB / 0.1 vCPU | **Scales to zero after 1 h**; reports say free signups closed |
| Railway Free | $1–5 monthly credit | Credit runs out; services sleep 5–10 min |
| Fly.io | No free tier for new orgs | $5/mo credit requires a card; cheapest machine ≈ $2.19/30 d |
| Northflank Sandbox | Up to $20/mo resources, **always on** | **Card required** |
| Free "bot panel" hosts (FadeHost, HeavenCloud, Wispbyte, NexCloud, Bothosting Spark) | Yes | 256–512 MB; **7–14 day re-login** rules; **Terms often forbid automating a user account** (Kerit Cloud explicitly does — see `KERIT.md`) → account-ban risk |
| Appwrite self-hosted | Software free, host not | Needs ~4 GB RAM Docker stack; pointless when Cloud Free covers this |

**Recommendation ladder**

1. Stay on Appwrite Cloud Free (already $0, already serverless).
2. Add a free external cron at 5 min → ~5-minute latency, zero rewrite. (Option A in the plan.)
3. Only if you need seconds: Oracle Always Free ARM VM → run `service/` unchanged.
4. Never pay for a free-tier container host to get "always on" — the ones that stay awake want a card.

---

## 4. What a *real* rewrite would look like (plan only — not executed)

Goal: one core package, many thin runtimes ("hexagonal" / ports-and-adapters).

```
telegram_copier/
  core/
    settings.py        # one env contract (API_ID, API_HASH, SESSION_STRING, DEST..., flags)
    telegram/
      client.py        # connect/disconnect, flood-wait handling, AuthKeyDuplicated
      fetch.py         # live window, backfill chunks, date chunks, copy-all
      deliver.py       # forward, copy-send, restricted-media fallback, albums
      gate.py          # cursor gate, recent dedupe, ad/GIF/copyright skip, sanitizer
    state/
      store.py         # Protocol: load() / save() / log_run() / snapshots
      appwrite.py      # current REST logic, moved verbatim
      sqlite.py        # portable adapter (SQLite/JSON) for Actions & local
    run.py             # run_once(settings, store, budget) -> result dict (no I/O globals)
  runtimes/
    appwrite.py        # main(context) -> thin: build settings+store, call run.run_once
    actions.py         # python -m runtimes.actions  (GitHub Actions / cron)
    service.py         # existing real-time listener
    cli.py             # run_now.py behaviour
  tests/               # split by module, drop tests/test_main.py
```

Why each step is required (traced to the current file):

| Step | Reason | Risk |
| --- | --- | --- |
| Extract `_appwrite_*` + `_build_state_payload`/`_compact_state_for_save` into `state/appwrite.py` | ~1,000 lines of transport mixed with logic; blocks any other backend | Low (pure move, mock-tested today) |
| Define `StateStore` protocol | Today state lives in 3 places with 3 code paths | Medium (snapshot recovery is subtle) |
| Split `_copy_source_messages` (770 lines) | It is the whole pipeline in one function; any host change touches it | **Highest risk** — 133 passing tests are the safety net |
| Replace `context` with `RuntimeContext.respond/log` | `main(context)` is Appwrite-shaped | Low |
| Normal imports instead of `importlib` path loading | `service/` cannot `import telegram_copier.core` cleanly today | Low |
| Delete/rewrite `tests/test_main.py` | 12 failures are stale API tests; they hide real regressions in CI noise | Low |

Effort estimate: **2–3 focused days** for a behaviour-preserving split; keep the 133
green tests as the contract. Payoff is portability (swap host in an afternoon), not new
features. A full "rewrite from scratch" is not justified: ~10k lines of working logic,
3.5k lines of tests, and months of filter/dedupe edge cases encoded in it.

---

## 5. Risky details to preserve in any rewrite

- **Session is single-owner.** One `SESSION_STRING` in two runtimes ⇒
  `AuthKeyDuplicatedError` and a dead session. Migrations must be switch-overs.
- **Cursor gate + `recent` window** (`ENABLE_CURSOR_GATE=1`) is what prevents hourly
  duplicates. Any host migration must carry the same state row over (Appwrite stays the
  source of truth — good).
- **`FORCE_FULL_LOOKBACK_COPY`** re-copies the whole window; never left on.
- **Flood wait** must halt with `flood_wait_seconds`, not retry-loop (each retry burns
  the budget and risks a ban).
- **300 s function timeout** ⇒ `RUN_TIME_BUDGET_SECONDS=240` + auto-continue chaining
  (capped at 10) is the current way to drain a backlog. On GitHub Actions the budget can
  be much larger (job limit 6 h), which is a genuine argument for the Actions runtime.
- **Media fallback**: protected channels need download+re-upload (20 MB cap);
  `MessageMediaWebPage` must be sent as text.
- **Free-tier traps**: Appwrite project pause after 7 days without *user* activity;
  GitHub public-repo schedules disable after 60 days without a commit; Oracle idle
  reclaim; panel hosts that forbid userbots.

---

## 6. Recommended next steps (no money, least risk)

1. **Now (0 code):** create a cron-job.org job → the deployed function URL every 5 min
   with a secret header. Verify destination messages arrive within ~5 min. Keep the
   hourly Appwrite schedule as the dead-man's switch.
2. **Week 1:** commit the state-write-back workflow (public repo) if you prefer GitHub
   Actions over a third-party pinger — it also keeps the 60-day timer alive.
3. **Only if minutes-latency is unacceptable:** provision Oracle Always Free ARM VM,
   run `service/` there with a *dedicated* session, point it at the same Appwrite state,
   then disable the function schedule.
4. **Later, optional:** the module split in §4, driven by the 133 existing tests, so the
   next host change is a one-file adapter instead of a 4,210-line edit.

---

---

## 7. Telegram Serverless (`core.telegram.org/bots/serverless`) — fit for THIS repo

Read from the official doc plus the Medium piece the user linked. Article is slightly stale:
`tasks` + cron `schedules` landed **8 Dec 2026** (CLI 0.3.0), after the article was written.

### 7.1 What it actually is

| Aspect | Reality |
| --- | --- |
| Runtime | JavaScript modules in a V8 isolate, next to the Bot API. **No npm packages, no filesystem, no WASM**, no timers (`setTimeout`) |
| Network | Only the SDK's `fetch` (outbound HTTP) |
| Identity | **The bot itself.** You never see a token; `api` *is* the bot. No user account, no MTProto session |
| SDK surface | `api` (full Bot API), `db` (SQLite + Drizzle-like builder), `cache`, `kv`, `tasks`, `InputFile` |
| Code layout | `tgcloud/schema.js`, `lib/`, `handlers/` (one per update type), `endpoints/` (Mini App), `tasks/` (background) |
| Scheduling | `schedules` block in `tgcloud.jsonc`: 5-field cron, **no seconds field, no timezone**, min granularity 1 min. Ticks that overlap are skipped, not queued, and a bot's scheduled runs are serialized |
| Long work | `tasks.enqueue(name, input, {delay|at})`, max 24 h ahead, **runs at most once, no auto-retry**; a task continues itself by enqueueing itself (same idiom as this repo's auto-continue) |
| Media | Bot API limits: upload ≤ 50 MB, download ≤ 20 MB |
| Cost | Durov announced it as **free** (Blockchain Life, 2 Dec 2026). **No published pricing, quota, CPU/memory limit or SLA.** Access is **gated** — the Serverless section must appear in @BotFather for your bot |
| Maturity | Docs since Jul 2026, Mini App hosting Oct 2026, tasks/schedules Dec 2026. ~50k beta testers claimed |

### 7.2 The blocker (decisive)

Telegram Serverless runs a **bot**, and the Bot API **cannot read channel history** and
**cannot read a channel at all unless the bot was added to it by that channel's admin**
(Bots FAQ: bots get posts only "from channels where they are a member"; there is no
`getChatHistory`). This repo copies from ~74 sources it does not own — that is exactly why
it authenticates as a **user session** (`SESSION_STRING`).

**Therefore: the copier as it exists cannot be deployed to Telegram Serverless.** Not
because of Python vs JS, but because the platform has no user-session equivalent.

Evidence: Bots FAQ (core.telegram.org/bots/faq), and the Bot API has no history method —
community answers confirm no bot can read a channel it was not added to.

### 7.3 What *would* be possible

| Path | Feasible? | Effort | Notes |
| --- | --- | --- | --- |
| **A. Port the copier as a bot** (source channels you admin) | ✅ | ~300–500 lines JS | Bot added as admin to each source → `handlers/channel_post.js` fires per post → `api.copyMessage` to destination. **Real-time, free, no VM, no Appwrite.** Sanitizer (~200 lines of rules) ports directly; dedupe → `db` cursor table or `kv`; backfill/date-copy/copy-all become impossible (no history read) |
| **B. Use it as the free cron pinger only** | ✅ | ~40 lines JS | One `schedules` entry `*/5 * * * *` → task does `fetch(APPWRITE_FUNCTION_URL, { headers: { 'x-cron-secret': ... } })`. Replaces cron-job.org. Keeps the Python copier untouched |
| **C. Host Relayroom (dashboard) as a Mini App** | ✅ | Medium | Static build served at `app<id>.tgcloud.ai`, actions via `endpoints/`. Needs CORS/platform entries for Appwrite; the platform's own `db` is not Appwrite |
| **D. Run the current Python/Telethon code** | ❌ | — | JS-only, no npm, no sockets, no subprocess |
| **E. Keep real-time user-session listening** | ❌ | — | Needs the always-on VM path (`service/`) |

### 7.4 Concrete port map (Path A)

| Today (Python) | tgcloud (JS) |
| --- | --- |
| `handlers` = poll loop over 74 sources | `handlers/channel_post.js` — **no polling at all**; Telegram calls you |
| `_sanitize_message_text`, ad/GIF/copyright gates | `lib/sanitize.js` — straight port of the regex rules |
| `_get_source_state` / `_set_source_state`, cursor + `recent` | `db` table `progress(source_id PK, last_id, updated_at)` or `kv` |
| Appwrite Saved Messages state / snapshots | unnecessary — no lossy polling window to recover |
| `_forward_with_fallback` / `_repost_messages_without_forward` | `api.copyMessage(...)` → `api.sendMessage`/`api.sendPhoto` fallback |
| `_run_once_sync` + `AUTO_CONTINUE` chain | `tasks.enqueue(ctx.task.name, ...)` self-chain (identical pattern) |
| 60-minute schedule floor | `"*/5 * * * *"`, or nothing at all (event-driven) |
| `RUN_TIME_BUDGET_SECONDS=240` | not needed |

### 7.5 Verdict

- **If you admin the source channels:** Path A is a genuine upgrade — real-time, free,
  no VM, no Appwrite, ~95% less code. Worth doing.
- **If you do not:** Telegram Serverless cannot host the copier. Keep the Appwrite
  function + free cron (or `service/` on a free VM) and use Path B at most.
- **Do not** bet production on it yet: no published quotas, no SLA, gated access, and
  the platform is weeks old.

---

## Sources

- Appwrite pricing and Free plan limits — https://appwrite.io/pricing.md , https://appwrite.io/docs/advanced/billing/free , https://appwrite.io/docs/advanced/billing/compute , changelog 2026-01-08 (free functions 5 → 2)
- Workers TCP sockets / protocols — https://developers.cloudflare.com/workers/runtime-apis/tcp-sockets/ , https://developers.cloudflare.com/workers/reference/protocols/
- Why MTProto clients can't run on Workers — https://github.com/cloudflare/workerd/discussions/1971
- MTProto-over-Workers proxy (proves TCP relay, not Telethon) — https://github.com/MHDLabs/TWP-CF
- GitHub Actions cron limits/billing — https://docs.github.com/en/billing/concepts/product-billing/github-actions , https://croncookbook.com/github-actions-cron
- Free container/VM tier survey (Dec 2026) — https://socketjournal.com/free-docker-container-hosting/ , https://freetiertracker.com/app-hosting/ , https://fastero.com/blog/free-python-hosting , https://livops.dev/en/hosting/free-telegram-bot-hosting , https://adminhub.tools/blog/telegram-bot-hosting/
- Telegram Serverless official docs — https://core.telegram.org/bots/serverless (read directly: module system, SDK, tasks, schedules, media limits, changelog Dec 8 2026)
- The linked article — https://medium.com/@springmusk/telegram-serverless-is-here-deploy-bots-with-zero-infrastructure-a32786499488
- Launch coverage / free-but-unpublished terms — https://teletop.org/en/blog/telegram-serverless-free-bot-mini-app-hosting , https://thetechrim.com/telegram-serverless/ , https://www.productfire.store/tech/telegram-serverless
- Bot API channel access limit — https://core.telegram.org/bots/faq ("What messages will my bot get?"), https://stackoverflow.com/questions/45002999/how-to-add-telegram-bot-to-public-channel-im-not-admin-of
