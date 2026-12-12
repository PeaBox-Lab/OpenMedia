# OpenMedia — Audit & Forward Roadmap

Audit basis: v3.0.0 codebase (December 2026), verified by running the test suite (9 tests, passing), live HTTP probes against isolated instances, instance-provider probing, and source inspection of `server.py` (318 lines), `app.js` (~165 dense lines / 60 KB), `index.html`, `styles.css`, `sw.js`, `manifest.webmanifest`. Companion documents: `docs/MARKET-AUDIT.md` (Nov 2026 market analysis, now a snapshot), `README.md`.

## 1. What OpenMedia is today (v3.0.0 → v3.1.0)

A local-first, API-optional Browser Hub: Python stdlib server (SQLite WAL, encrypted credential vault, 10-minute server cache) + single-page frontend, serving local files, pasted provider links (embeds), an in-app browser for 18 providers, and structured API discovery (YouTube/Piped, Vimeo, Dailymotion, PeerTube, Internet Archive, media.ccc.de). Library state (items, queue, history, progress, preferences incl. playlists/subscriptions/bookmarks/reminders) persists server-side; local files never leave the device. Real strengths worth keeping: zero-dependency install (`python server.py`), loopback-only binding, per-request SQLite with WAL, import preview, maintenance tools, encrypted vault, keyboard-first UX, PWA shell.

## 2. Audit findings (verified), severity-ordered

| # | Finding | Evidence | Severity |
|---|---|---|---|
| A1 | **Static server exposed everything under the repo root**: `GET /server.py`, `/tests/…`, and — with the default `data/` inside the root — the SQLite database were served (200). With a saved vault, `/data/.vault-key` + secrets were one path away. Path check was a string-prefix test (sibling-prefix bypass class). | Live probe: `/server.py` 200, `/data/openmedia.db` 200 | **High** (loopback-only, but trivially reachable via any local process or rebinding) |
| A2 | **No Host validation (DNS rebinding)** and **no Origin/CSRF guard on POSTs**: a forged `Host: evil.example` received `/api/backup`; a foreign-Origin `text/plain` POST to `/api/state` succeeded (state-wipe/restore/settings-write from any visited website). | Live probe: backup 200, foreign POST 200 | **High** |
| A3 | **Runtime DB committed to git** (`data/openmedia.db{,-wal,-shm}` tracked; no `.gitignore`). Library/history in VCS history. | `git ls-files` | **High** (privacy; history rewrite needed if ever shared) |
| A4 | **All default Piped instances dead** (403/410/502 probed Dec 2026) → headline “keyless YouTube search” broken out of the box; failure was silent-ish (warning only). | Live probe of 12 Piped + 8 Invidious candidates; only `api.piped.private.coffee` answered | **High** (core USP) |
| A5 | **Claim-vs-code gaps**: Rumble + media.ccc.de listed as playable but absent from `parseWeb` (fell through to external browsing); Odysee offered in API Discovery but server search silently returned empty (docs claimed LBRY `claim_search` that never existed in code); YouTube URL without id produced `embed/undefined`; Instagram reels embedded via `/p/…/embed`. | Source + live probe (`provider=odysee` → `results:[]`, no warnings) | Medium |
| A6 | **No security headers** (no CSP, nosniff, framing, permissions policy) on any response. | Header inspection | Medium |
| A7 | **Unbounded POST body** (memory DoS) and **SQLite connections never closed** (`with db() as con` commits but does not close; no `.close()` in server). | Source inspection | Medium |
| A8 | **Health endpoint loaded the entire library** twice-ish per call (`len(saved_state()['items'])`) — O(n) on every settings open. | Source | Low |
| A9 | **PWA not installable**: manifest `"icons":[]`, no version field; service-worker cache version (v3.0.1) drifted from app version (3.0.0); no version single-source test. | Files | Low |
| A10 | **Zero accessibility labels** (`aria-label` count 0), icon-only controls rely on `title`; several suspected frame-blocked embeds (Reddit/X/TikTok vary by post) unverified live. | Source count; embeds not live-verified in audit | Low |
| A11 | **Test coverage thin**: 9 happy-path smoke tests; nothing for security, parsing, embeds, vault, or error paths; hardcoded test port. | `tests/test_smoke.py` | Medium |
| A12 | **Maintainability**: `app.js`/`index.html` are a handful of mega-lines; server mixes dense one-liners; state is payload-JSON in SQLite (no migrations/indexes beyond PK; acceptable at this scale, a ceiling later); custom HMAC-stream vault cipher (encrypt-then-MAC, sound construction for local secrets, but nonstandard — document, don't oversell as “AES”). | Source | Low |

Not findings: loopback binding, vault file permissions intent, `esc()` usage in rendering (no XSS vector found in main flows), iframe sandbox on the browser hub, WAL + parameterized queries throughout.

## 3. Shipped in 3.1.0 (“Follow”, this build)

- **A1/A2/A6/A7/A8 fixed**: static allowlist (404 for file-like non-allowlisted paths, SPA fallback otherwise); Host allowlist (`127.0.0.1`/`localhost`/`::1`) → 403; POST requires same-site Origin (or none for local tools) + `application/json` → 403/415; CSP/nosniff/DENY/permissions headers on all responses; 25 MB body cap → 413; `db_conn()` always closes; health uses `COUNT(*)`.
- **A3 fixed (forward)**: `.gitignore` for `data/*`, DB files untracked via `git rm --cached` (working copies untouched). **Action for maintainers: if this repo was ever pushed/shared, rewrite history (e.g. `git filter-repo`) — untracking does not purge old commits.**
- **A9 fixed**: generated 192/512 PNG icons (maskable), manifest `version`, SW cache `v3.1.0` precaching icons, version-consistency test.
- **A5 fixed**: Rumble + media.ccc.de `parseWeb` embeds, Instagram reel embeds, YouTube id guards; paste-only providers warn honestly; unknown provider → 400.
- **A4 mitigated**: defaults now `api.piped.private.coffee` (verified live) + `pipedapi.kavin.rocks`, env-overridable (`OPENMEDIA_PIPED`). Instance churn is structural — see 4.0 auto-discovery below.
- **3.1 feature — Follow**: `/api/feed` keyless subscription feeds (YouTube channel via Piped channels endpoint with official-RSS fallback, `/@handle` resolution, PeerTube account/channel endpoints, Internet Archive collections; graceful warnings otherwise), sidebar ↻ refresh, New Episodes inbox (`newfeed` view, NEW badges, per-subscription unread counts, mark-read on exit), feed metadata persisted + exported, Media Session controls, real PiP attempt for native video.
- **A10 partially**: landmark controls gained `aria-label`s; embed health remains roadmap (3.2).
- **A11 improved**: 25 tests (security, allowlist, validation, feed parsing, Piped mapping, vault tamper, versions). Live-verified: YouTube keyless search (12 results), YouTube channel feed (12 results), all 18 security probes.

## 3b. Shipped in 3.2.0 (“Offline & Playback”)

Implemented the 3.2 items from §4 (below, now marked shipped/residual): yt-dlp offline saves with SQLite job tracking + Range file serving; embed-health diagnostics (live-verified: Reddit + ccc.de event pages are frame-blocked, most others allowed); Piped startup health-ordering; per-provider speed memory; chapter strip; Media Session position; and a media.ccc.de search rebuild after live probing showed the frab API had moved identity/links to events (old code emitted `/v/None`). All five keyless search providers live-verified (12 results each); a real 788 KB download completed, ranged, played-file metadata verified, and deleted through the API. Tests: 33. One classifier bug was caught by live header inspection and fixed (`frame-ancestors` does not fall back to `default-src` per CSP spec — Vimeo/TikTok/Instagram were false-flagged before the fix).

## 4. Forward roadmap

### 3.2 — Offline & Playback (shipped in 3.2.0; residuals)
Shipped: yt-dlp sidecar (argv exec, 2-job concurrency, SQLite job tracking, Range-streamed playback, cancel/delete, private-URL rejection); embed-health probe (16 origins, XFO/CSP `frame-ancestors` classification — Reddit post pages + ccc.de event pages are `SAMEORIGIN`-blocked, see below); startup Piped health-ordering; per-provider speed memory; description chapters; Media Session position state; media.ccc.de search rebuilt on the current frab API shape (direct-MP4 playback).
Residuals:
- **Reddit/X playback**: shipped in 3.5 as official-widget srcdoc embeds (replacing blocked post-page iframes and Twitframe); parsing unit-tested, but widget rendering still wants a real-browser visual check.
- **Pasted media.ccc.de links**: shipped in 3.5 via `/api/resolve` (slug → event → direct MP4), live-verified.
- **Embed-health probe uses sample URLs** — policies can differ per content (e.g. ccc.de 404 pages vs real events); treat output as heuristic, and prefer real-item probes (via API-discovered items) when available.
- Offline saves: surface source licence where known; consider format/quality choice and audio-only extraction (`-x`) as explicit user options.

### 3.3 — Sync & Share (core shipped in 3.3.0; residuals)
Shipped: E2E-encrypted **WebDAV** sync (PBKDF2-600k → AEAD; AES-256-GCM via `cryptography` when present, HKDF-separated HMAC-CTR fallback otherwise); vault upgraded to versioned v2 tokens with v1 read-compatibility; passphrase never stored (asked per operation); pull-preview before apply; pre-sync local backup file; ETag-based conflict guard (409 until pull or explicit overwrite). Live-verified against a local WebDAV double: ciphertext-only remote, wrong-passphrase rejection, restore round-trip, conflict + force-overwrite.
Residuals:
- **Collaborative playlists** on the same blob model; **OAuth device flows** (YouTube/Twitch with user-supplied client IDs) — passwords still never touch OpenMedia.
- **Vault export/recovery UX** beyond rotation (shipped 3.5).

### 3.5 — Complete the connections (shipped in 3.5.0)
- **S3 transport** for sync: stdlib SigV4 signing (deterministic unit-tested shape; live-verified against a local S3 double capturing the Authorization header — real-AWS verification still advisable), same blob/conflict/preview flow.
- **Merge apply** for sync pull: union semantics per collection (items by id remote-wins, progress newest-wins, history latest-per-item, playlists/reminders/bookmarks/subscriptions unioned), still behind a pre-sync backup. Live-verified union of diverged libraries.
- **Share snapshots**: tokenized read-only JSON snapshots (`/api/shares/<token>`, list/revoke in UI), loopback-served by design; `blob:` local files excluded.
- **Vault key rotation**: backup → swap → verify → cleanup, auto-restore on failure, unit-tested to preserve secrets.
- **media.ccc.de resolve**: `/api/resolve` maps pasted `/v/<slug>` URLs to direct-MP4 playback via frab search (live-verified); **Reddit/X widget embeds** replace blocked-page/Twitframe iframes (official embed scripts via srcdoc, CSP-allowlisted; needs a real-browser visual check). `parseWeb` gained Node-executed tests (11 URL shapes).

### 3.4 — Intelligence (shipped in 3.4.0, on-device only)
Shipped: text-token-aware “more like this” (stopword-filtered title/description overlap blended into the existing heuristic, re-ranking the top-50 pool); cross-provider dedupe in Maintenance (normalized title + duration spread ≤3s, alongside exact-URL groups); tag suggestions in the details dialog (library vocabulary matched against title/description); weekly digest appended to Usage insights (plays/provider this week, unread feed episodes, top Watch Later, in-progress count). Pure-function JS units (tokeniser, digest) are covered by Node-executed tests when Node is present.
Residuals: TF-IDF proper (IDF weighting) or embeddings for reco v3; dedupe needs a merge-review UI for non-exact matches (today Maintenance merges by group — review the group list first); auto-tag from scratch (non-library vocabulary) and digest export.

### 4.0 — Platform & maintainability (3.6.0 groundwork shipped; packaging pending a toolchain decision)
Shipped in 3.6.0: formal `schema_version` stamping (`PRAGMA user_version`) with indexes on `items(updated|library)`, `downloads(created)`, `cache(created)`; a release packager producing app-files-only zips (runtime data excluded by allowlist + test); GitHub Actions CI (Python 3.10–3.13 × Node 20, full suite + syntax check — also covers the no-`cryptography` fallback path).
Remaining:
- Package as a signed desktop app (Tauri preferred for size; Electron fallback) with auto-update; keep the zero-dependency `python server.py` path as the portable fallback. Needs a toolchain/signing decision from the maintainer.
- Split `app.js` into ES modules with a real build step + linter/formatter in CI; format `index.html`; move version to a single source (`VERSION` in server, injected into manifest/SW at startup or asserted by test — test already guards drift).
- Paginated state sync (today every save uploads the whole library — fine ≤10⁴ items, a ceiling beyond), building on the 3.6 indexes/`user_version` migration hook.
- Auto-discovery of healthy Piped/Invidious instances from an external list: probed Dec 2026 — `piped.video` serves a JS app (no JSON list endpoint found), so this stays on the built-in candidate pool + startup health-ordering (3.2) until a maintained list source exists.

### Non-goals (reaffirmed)
Hosting/transcoding (Kodi/Plex territory), DRM circumvention, credential harvesting, scraping against provider terms, phone-home analytics. The USP stays: *one local-first library for local files and the top video sites of the web — no account required, keys optional, data portable.*

## 5. Risks & mitigations
- **Provider/API drift** (instant, observed with Piped): data-driven catalog, per-provider graceful degradation, honest warnings, embed-health diagnostics (3.2).
- **Instance churn**: env override today; health-ordered auto-discovery in 3.2/4.0. Never hard-fail the app on a dead instance.
- **Security regressions**: keep the new guard tests; any new endpoint must inherit Host/Origin/content-type policy by default; never serve outside the static allowlist.
- **Privacy**: runtime data stays git-ignored and loopback-only; sync (3.3) is opt-in and E2E-encrypted; old git history containing the DB is the one residual exposure (see §3).
- **Legal/ToS**: sign-in happens on provider sites; offline saving (3.2) is user-initiated for permitted content only, with licence surfacing.
