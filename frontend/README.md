# Copy Desk — live dashboard for the Telegram copier

A single-page dashboard that reads **only GitHub Actions data**:

- the copier's public feed — `https://raw.githubusercontent.com/<repo>/copier-feed/feed.json`
  (written by the copier after every pass: stats + the posts it just copied)
- the repository's workflow runs — `https://api.github.com/repos/<repo>/actions/runs`
  (copier + watchdog status, last 40 runs)

No Appwrite, no Telegram credentials, no backend. Everything is fetched from the browser.

## Run

```bash
cd frontend
npm ci
npm run dev        # http://127.0.0.1:4173
npm run build      # static build in dist/
npm run preview    # http://127.0.0.1:4174
```

## Settings (gear in the masthead)

- **Repository** — default `mdsarfarazalam840/telegram_copier`
- **GitHub token** — optional, read-only. Without it the public API allows 60 requests/hour;
  the page polls runs every 3 minutes in that mode and every 15 s with a token.
  The token is kept in `localStorage` and only ever sent to `api.github.com`.
- **Refresh interval** — the feed itself (raw.githubusercontent.com) is polled on this timer.

## What it shows

| Area | Source |
|---|---|
| Headline (Copying / Sleeping / Halted / Flood wait) | latest copier run + feed stats |
| Stats: copied · live-first · backlog · sources quiet | `feed.stats` (`copied`, `live_front_copied`, `pending_estimate`, `sources_unchanged`) |
| Runs strip — one block per copier run, colour = state | Actions API |
| The Ledger — copied posts, newest first | `feed.items` |

## Tests

```bash
npm test             # node --test (pure logic in lib.js)
npm run test:browser # playwright (needs: npx playwright install chromium)
```

## Files

- `lib.js` — pure helpers (formatting, run normalisation, filtering) — unit-tested
- `app.js` — polling + rendering (no framework)
- `styles.css` — the design system: ink/parchment, vermilion signal, Instrument Serif +
  JetBrains Mono, hairline rules, editorial ledger rows
- `index.html` — page shell + settings dialog
