# Operations

Work in progress: the full runbook (daily run, monitoring, restore, secrets, costs) is written as the VM setup
proceeds. This file names secrets only, never their values.

## Daily schedule and the automatic cutover (PC -> GitHub Actions)

- **Daily pipeline** (`.github/workflows/pipeline.yml`) has two independent clocks:
  - GitHub's cron: 05:30 UTC with backup times 06:40, 08:50 and 11:10 UTC (GitHub may delay or drop a scheduled event;
    on 01.12.2026 it fired nothing for this repo all day);
  - the PC relay: right after its 06:30 upload it starts the pipeline (`workflow_dispatch`, `trigger=relay`) with the
    owner's Git Credential Manager login (in memory); the result is in `relay-heartbeat.json` `pipeline_dispatch`.
  Unattended runs (cron or relay) exit at once if an unattended run already succeeded today (`--skip-if-done`; a manual
  run doesn't count). Each unattended run writes the UTC day's result into `heartbeat.json` `scheduled_days`.
- **Cutover** (`.github/workflows/cutover.yml`; after every pipeline run via `workflow_run`, plus 08:30 / 13:30 /
  19:30 UTC; idempotent): when the two newest `scheduled_days` are consecutive days, both successful, and the newer is
  today or yesterday, it deletes the public `pages` branch (the old PC publish path, acceptance L3) and sets
  `cutover=done` in `control/flags.json`. (The owner's rule was "2 consecutive successful scheduled runs"; since
  GitHub's scheduler did not fire, a relay-started run counts as unattended too - manual runs never count.)
- **PC side** (`ops/relay.py` `pc_cutover`, at the relay task's next run after `cutover=done`): disables
  `SupermarketFamilyPage`, runs `ops/check_no_local_data.py`, and deletes local price/history data only if the history
  backfill is confirmed in the private repo AND a restore test from it passes (pre-approved by the owner). Keeps code,
  config, lists.json and history.json. Every deleted path and size -> `control/cleanup-log.json`; result in
  `relay-heartbeat.json` `pc_cutover` and in the "Daily status" issue.
- **Relay-bundle cleanup**: relay-YYYY-MM-DD releases older than 3 days are deleted only after their data is in the
  history backup (full/delta); each deletion is logged in health.json.

## Carrefour branch-ID table

About half of Carrefour's price files carry an old branch code as `<StoreId>` (the file for branch 402 says 109).
The Stores file shows that code in the branch's name: `... (1090)`.

- `carrefour_ids.json` on the `control` branch of the private data repo maps branch → old code, with the name
  evidence. Edit it in the GitHub web editor: a mapping with `"status": "new"` was accepted by the name rule and
  waits for review; set it to `"reviewed"`, or move the branch to `"blocked"`.
- Every file is checked per day:
  - a1: each branch gets at most one file. Re-issues during the day: the newest wins. Two files at the same time
    for one branch, or one file used for two branches: both rejected.
  - a2: inner ids are reused (117 is branch 117's id and branch 407's old code). Files sharing an inner id are
    compared by content (item code + price rows). If they are 98% or more the same, the old-code file is a copy
    and is rejected; if they are clearly different, both are kept.
- Issues: "Carrefour: new branch-ID mappings to review", "Carrefour: copied or doubled price files".

## Privacy check (cannot be skipped)

Every upload to the private data repo and every site bundle goes through `ops/privacy_check.guard()`, called inside
the upload function itself (`put_asset` of both storage back-ends in `ops/pipeline.py`) - there is no flag and no
other upload path. A site bundle gets the full check (personal files such as saved lists / search history / the
family config, logs, git folders, tokens or private keys); any other file is scanned for secrets. On a hit the upload
is refused and nothing is sent. The Pages deploy workflow runs the same check before deploying.
Test: `tests/test_ops.py` `UploadGuard` (a planted token / personal file aborts the upload).

## Tokens (names only)

- `ACTIONS_DATA_TOKEN` - Actions secret in the public repo; fine-grained, supermarket-prices-data only; Contents R/W,
  Issues R/W, Metadata R. No expiry (owner's decision, minimal scope). Rotation: create a new token with the same
  scope, replace the secret (Settings -> Secrets and variables -> Actions), run "Verify data token", revoke the old one.
- The relay VM's token - only in the VM's env file (see the relay section, when it exists).

## PC relay (Carrefour, Victory, Mahsanei HaShuk, Hazi Hinam)

`ops/relay.py`, run by the Windows task `SupermarketRelay` (definition: `ops/relay_task.xml`): daily 06:30 and 30 min
after logon (exits at once if today's relay already succeeded), as the logged-in user with standard rights, hidden,
network required, stopped after 2 hours, never wakes the PC. Light on the 8 GB PC (`ops/light.py`): a catch-up start
(logon, or a missed 06:30) waits up to 90 min for the PC to be idle (no keyboard/mouse for 5 min); skipped on battery
below 30 %; a Windows job object caps the whole run (relay + every child process) at 500 MB committed memory,
below-normal priority (the relay itself in background mode), and kills any leftover child when the relay exits; one
chain and one branch at a time; the snapshot is built one branch at a time. The heartbeat records `mode`, `peak_mb`,
`run_s` (and `last_skip` / `last_error`). Works in a temp folder deleted after
each run; uses the PC's GitHub login (Git Credential Manager, in memory). Uploads release `relay-YYYY-MM-DD`
(Parquet + zstd, ~7 MB/day) and `control/relay-heartbeat.json` to the private data repo. Runs only while the user is
logged in (no stored Windows password - owner's decision). Portable: Python + the repo + a GitHub login.

## Sources of the Israel-only chains (Carrefour, Victory, Mahsanei HaShuk, Hazi Hinam)

Order each day (`ops/sources.py`, run by the pipeline before the build) - relay first since 01.12.2026, because
Kaggle loses about 1/5 of the prices (the item row stays, `itemprice` is empty; checked against the relay's parse of
the same branch-day files: Carrefour 2,665/2,665 and Hazi Hinam 33,353/33,363 of those items have a price there):
1. **PC relay of today or yesterday** (`relay-YYYY-MM-DD`: the original XML files, complete) for every chain it has.
2. **Kaggle mirror** `erlichsefi/israeli-supermarkets-2024` (public download, no account; CC BY-NC-SA 3.0 IGO) for
   Carrefour (incl. its Yeinot Bitan branches), Victory and Hazi Hinam - only for a chain (1) did not supply, and only
   when every gate passes:
   - freshness: dataset version <= 24 h old, each branch's file from today or yesterday;
   - accuracy: the cross-check against our own direct downloads (same source files) matches >= 99.5% on >= 500 pairs
     (below: issue "Kaggle mirror mismatch");
   - completeness: every branch has a valid price on >= 98% of its rows, and >= 98% of the relay's row count for the
     same branch and day when we have it. One branch below -> nothing of that chain from Kaggle that day
     (`sources.kaggle.<chain>.completeness`, rows lost: `dropped_rows.kaggle_non_numeric_price`).
   HTTP 401/403/429: issue "Kaggle download blocked". Kaggle data is untrusted input: CSV only, our validation, never executed.
3. **Older relay release / last good data** (<= 7 days; Kaggle-sourced leftovers are removed, never "last good"), then
   the chain drops out and the page says "אין נתונים עדכניים – הרשת לא מפרסמת כרגע" (health.json `not_publishing`);
   it returns as soon as it publishes. Mahsanei HaShuk is relay-only.
`health.json` `sources` records the relay release used, the Kaggle gates and which source each chain used.

### Source tags and the one switch
Every price file carries its source in its marker (`source=pc-relay`, `source=kaggle`; none = direct) and each
branch in the site data gets `src`. **To remove all Kaggle-derived data** (e.g. if the project becomes commercial):
set the environment variable `IL_SOURCES_OFF=kaggle` for the pipeline (workflow env / VM env file) - the build then
skips every Kaggle file; also remove the credit line (family/daily_page.py, "מקורות ורישיון" + footer).

### Relay bundles
Transport only: releases older than 3 days are deleted by the pipeline **only after** that day is in the history
(`full-`/`delta-<day>` in `history-YYYY-MM`); every deletion is logged in health.json `relay_cleanup`.

## site-v2: UI review and merge gate

All building and browser testing runs on GitHub Actions (owner's rule: on the PC only light edits, unit tests, git).
- `site-v2 UI review` (`.github/workflows/site-v2-ui.yml`, by hand): builds the v2 site from today's data, runs
  `ops/ui_check.mjs` (axe-core 4.10.2 on home / picker / results / savings open, phone 375 px + desktop, light + dark;
  44 px tap targets, visible focus, the picker's focus trap / Esc / focus return, reflow at 320 px), Lighthouse
  performance + accessibility, the speed runs and the XSS / CSP check; pushes the screenshots to the `ui-shots`
  branch and posts them with the numbers on PR #11.
- `site-v2 gate` merges PR #11 only when every target in `ops/site_gate.py` passes (speed P1-P5, S4, accessibility
  A1-A6: Lighthouse accessibility >= 95, 0 serious/critical axe violations, ...) AND - this one time - the owner has
  put the label `design-ok` on PR #11. Later site-v2 pull requests need only the automatic gates.
- The installable app: `family/pwa.py` writes `manifest.webmanifest`, `icons/` and `sw.js` (service worker: app shell
  + content-hashed data cache-first, page and `d/manifest.json` network-first; the last search runs offline, labelled
  with its dates; the list is kept only on the visitor's phone, "ניקוי" deletes it).

## Security

Goal: only the owner can see secrets or change anything; nothing sensitive can leak. Re-check everything with
`python ops/security_audit.py` on the owner's PC (uses the Git Credential Manager login in memory; writes the
evidence to `control/security.json`, shown as SEC1-SEC12 in the "Daily status" acceptance table).

**Accounts (owner):** GitHub 2FA (authenticator app, recovery codes offline), Google 2-Step + passkeys, PC lock.

**Repos and GitHub settings**
- SEC1 `main` of the public repo: ruleset "protect main" - no force-push, no deletion, required status checks
  `tests` and `privacy` (GitHub Actions), no bypass. Every change goes through a pull request; the site-v2 gate merges
  its open PR only through the same checks. The private repo cannot have rulesets or branch protection on the Free
  plan (GitHub Pro needed); it is protected by access: only the owner, and a token scoped to it alone.
- SEC2 secret scanning + push protection: on (public). Not available for the private repo on Free.
- SEC3 Dependabot alerts: on (both). Version updates (`.github/dependabot.yml`, pip + GitHub Actions, weekly) as pull
  requests, triaged by `.github/workflows/dependabot-triage.yml` (owner's rule, 01.12.2026):
  - patch / minor -> GitHub auto-merge, which merges only after main's required checks (`tests`, `privacy`) pass;
    actions stay pinned to commit SHAs (Dependabot updates the SHA and the version comment);
  - major -> never merged automatically; an issue "Dependabot major update: <name>" opens. Review: read the release
    notes for breaking changes that touch how this repo uses it, check the PR's checks, then merge or close the PR
    with the reason. First review 01.12.2026: PRs #2-#9 merged (checkout 7, setup-python 7, setup-node 7,
    upload-artifact 7, upload-pages-artifact 5: node 24 runtime; hidden files no longer uploaded to Pages - the site
    has none; package-manager caching needs a package.json - none here; pip-install input removed - unused).
- SEC4 Actions: runs from outside contributors / forks need the owner's approval (all external contributors);
  default `GITHUB_TOKEN` = read; no `pull_request_target`.
- SEC5 nobody else: collaborators = owner only, no invitations, deploy keys or webhooks (both repos). Installed
  GitHub Apps and authorized OAuth apps: check https://github.com/settings/installations and
  https://github.com/settings/applications (no API for this).

**Workflows** (SEC6, enforced by `tests/test_ops.py` WorkflowRules in CI): `permissions: {}` at the top and only what
each job needs; every action pinned to a full commit SHA with the version as a comment (Dependabot proposes updates);
`persist-credentials: false`; no `${{ }}` inside `run:` (values go through `env:`); secrets never echoed; no `set -x`.

**Logs** (SEC7): 01.12.2026 all 59 public run logs were scanned (tokens, Windows user paths, e-mail, price rows). No
secret leaked. Three runs of 24.11 (the old family page) printed the family's basket names and totals: the runs and
two old caches were deleted, the FAMILY_CONFIG secret (not a credential) deleted, and `daily_page.py` no longer prints
anything personal in CI. Logs are kept 90 days; to re-check, download a run's logs (run page -> Download log archive) and search them for tokens, user paths and personal names.

**Secrets** (SEC8)
| secret | where | scope | expiry | used by |
|---|---|---|---|---|
| ACTIONS_DATA_TOKEN | Actions secret (public repo) | fine-grained, only `supermarket-prices-data`: contents + issues read/write | none (owner's decision), yearly rotation | pipeline, deploy, watchdog, cutover, perf, site-v2 gate, secret scan, verify-data-token |
| GITHUB_TOKEN | per run, automatic | read by default + per-job grants | the run | all workflows |
| Git Credential Manager login | Windows Credential Manager on the PC | the owner's GitHub login | until revoked | git pushes, PC relay (read in memory, never written) |
Nothing else: FAMILY_CONFIG deleted 01.12.2026; Kaggle needs no token; the VM token was never created (VM cancelled).

Rotating ACTIONS_DATA_TOKEN (yearly - the weekly secret scan opens "Rotate ACTIONS_DATA_TOKEN" after 365 days):
1. GitHub -> Settings -> Developer settings -> Fine-grained tokens -> Generate: resource owner SegevDataScience, only
   repository `supermarket-prices-data`, permissions Contents read/write + Issues read/write, expiry as decided.
2. Public repo -> Settings -> Secrets and variables -> Actions -> ACTIONS_DATA_TOKEN -> Update -> paste (never in chat).
3. Actions -> "Verify data token" -> Run workflow (checks write/read/delete/issue, records the date).
4. Delete the old token in Developer settings. The reminder issue closes on the next weekly scan.

**Secret scan** (SEC9): `.github/workflows/secret-scan.yml`, Mondays - gitleaks 8.30.1 (official release, SHA-256
checked) over the full history of both repos and the published site bundle. A hit opens "Secret found" in the
private repo with rule / file / commit only. If real: rotate the secret first, then remove it from history.

**The website**
- SEC10 every chain / Kaggle / map value is untrusted text: it reaches the page only through `esc()` (escapes
  `& < > " ' \``), codes are escaped, coordinates go into links as numbers. `ops/xss_check.mjs` runs before every
  publish: it serves the built site with every store name, address, brand, chain name and the searched products'
  names replaced by `<img src=x onerror=...>` / `<svg onload=...>` strings, runs a search in headless Chrome, opens
  every row and map pin, and fails the run if anything executed, became an element, or the CSP blocked something.
- SEC11 `Content-Security-Policy` (meta): `default-src 'self'; script-src 'self'` (no inline, no third-party scripts:
  the page script is `app.js`, Leaflet 1.9.4 self-hosted in `family/static/leaflet` and checked against the cdnjs
  SRI hash; no Google Fonts), images `self` + `data:` + `tile.openstreetmap.org`, requests `self` +
  `nominatim.openstreetmap.org` (street look-up), `object-src 'none'`, `base-uri 'none'`, `form-action 'none'`. The
  bundle passes the privacy check and gitleaks (no secrets, no private URLs) before every deploy / weekly.

**The PC** (SEC12): no token in files, environment variables or the scheduled tasks - the relay reads the Git
Credential Manager login in memory. `python ops/check_no_local_data.py --tokens` scans the project folder (incl.
`.git/config`), the usual credential files, the persistent environment and the Supermarket* tasks (prints where +
which pattern, never the value). 01.12.2026: nothing for this project; other credentials on the PC that this
project does not use: `~/.kaggle/kaggle.json` and the user variables OPENROUTER_API_KEY, GEMINI_API_KEY,
APIFY_TOKEN (the owner decides whether to keep them).

**Site sources (internal):** the page names a source only when it must: the Kaggle credit (CC BY-NC-SA) appears in
"איך ההשוואה עובדת" only on days the published data contains Kaggle-sourced branches. The full source record per
chain and branch stays internal: `health.json` `sources`, the `src` tag per branch, this file, the private repo.

**Freshness notice (every visitor):** built with the data (`family/integrity.py` `freshness_notice`, stored in
`health.json` `notice`, shown as plain text): line 1 names only the chains whose newest prices are older than
YESTERDAY (Israel date - yesterday's prices are normal, chains publish once a day), each with its last update
("מחירי חלק מהרשתות לא עודכנו היום: קרפור (עודכן לאחרונה 29.11), ..."), and only when the chains are not all on the
same date; line 2 the chains left out (no current prices, or older than 7 days: "לא נכללו בהשוואה: ..."). Nothing
otherwise. It never says where or how data is fetched (no PC / cloud / relay / Kaggle / Israel-abroad). The page's
"עודכן" is when the data was built, in Israel time (`daily_page.data_stamp`).

**Backup cron times and late schedule events:** GitHub's scheduler is unreliable for this repo (a 15-minute probe got 0
deliveries in 16 h on 01-02.12.2026; a pipeline event arrived at 00:12 UTC, ~13 h late). An unattended run counts as
the day's run (`day_done` in the heartbeat - backup times then skip) only if it started at or after 05:00 UTC, when the
chains' files of the day exist (`DAY_FILES_UTC_HOUR`); an earlier one still builds and publishes.
