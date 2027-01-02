# Security

## What this repo holds
This repository is **public** and contains only code. No credentials live here:
`API_ID`, `API_HASH`, `SESSION_STRING`, `DESTINATION_CHANNEL_ID` and
`SOURCE_CHANNEL_IDS` are GitHub **repository secrets**, read only by workflows on
the default branch.

## Hardening in place
- **Triggers:** the copier and watchdog workflows run only on `workflow_dispatch`
  (and the watchdog's schedule). There is **no** `pull_request` /
  `pull_request_target` trigger, so a fork cannot execute workflows or read the
  secrets.
- **Least privilege:** `GITHUB_TOKEN` defaults to read-only at repository level;
  each workflow declares exactly what it needs (`contents: read`, plus
  `actions: write` for the chain/watchdog dispatch).
- **Immutable dependencies:** every GitHub Action is pinned to a full commit SHA
  (with a `# vN` comment), and `requirements.txt` / `requirements-dev.txt` are
  hash-pinned and installed with `pip --require-hashes`.
- **Branch protection:** `main` is protected by a ruleset (no force-push, no
  deletion, PR required for non-admins).
- **No local session sharing:** `SESSION_STRING` must only be used by the GitHub
  Actions copier. Running another client with the same session string from a
  different IP makes Telegram revoke the key (`AuthKeyDuplicatedError`).
- **No secrets in logs:** the runner masks secret values; the copier prints only
  counts and destinations.

## Reporting
If you find a problem, open a private security advisory (Security → Report a
vulnerability) instead of a public issue.
