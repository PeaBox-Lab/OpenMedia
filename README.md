# OpenMedia Lite v3.6.0 — Platform groundwork

The 3.6 milestone lays the 4.0 foundation without breaking the zero-dependency promise: **formal DB schema versioning with indexes**, a **release packager** (`python package_release.py` → `dist/openmedia-lite-3.6.0.zip` with app files only, never your library/vault), and **CI** (GitHub Actions: Python 3.10–3.13 + Node test matrix). All features from 3.5–3.1 are retained.

## Added in 3.6

- **Schema versioning** — `PRAGMA user_version` is now stamped (`SCHEMA_VERSION`) on every DB open, with indexes on `items(updated|library)`, `downloads(created)`, and `cache(created)` so library state loads and maintenance counts stay fast as libraries grow.
- **Release packager** — `package_release.py` builds a distributable zip from an explicit app-file allowlist (server, frontend, docs, icons, launchers). Runtime data — the database, your vault key, and saved secrets — can never be packed (asserted in tests).
- **CI** — `.github/workflows/tests.yml` runs the full suite (and `node --check app.js`) on Python 3.10–3.13 × Node 20 for every push/PR. This also exercises the stdlib HMAC vault path on runners without `cryptography`.
- Tests: 52.

## Retained from 3.5

- **S3 sync transport** — the Sync & share dialog gains a WebDAV/S3 switch: full object URL + access key + region + secret (vault-stored), signed with AWS SigV4 from the stdlib (host, `x-amz-date`, `x-amz-content-sha256`). Same encrypted blob, conflict guard, and preview flow as WebDAV.
- **Merge sync apply** — after Pull preview, “Merge with remote” unions items by id (remote wins duplicates), libraries, queue, history (latest per item), progress (newest `updated`), subscriptions (by URL), playlists (by name, items unioned), reminders/bookmarks (by id) — still backed by a pre-sync backup file.
- **Share snapshots** — sidebar 🔗 Share snapshot creates a read-only link (`/api/shares/<token>`) for all/favorite/Watch Later/queued scope, copyable or downloadable as JSON importable by another OpenMedia; revoke any link from the same dialog. Served by this device only (loopback) — download the JSON to send it elsewhere. Local-file `blob:` URLs are excluded.
- **Vault key rotation** — API settings → “Rotate vault key” re-encrypts all secrets under a fresh key with backup-and-restore-on-failure semantics.
- **media.ccc.de paste-to-play** — pasted `media.ccc.de/v/<slug>` links now resolve through `/api/resolve` (frab API slug match) to the direct MP4 recording, instead of the frame-blocked event page. Live-verified against the real API.
- **Reddit/X official widget embeds** — Reddit posts and X posts now render via the providers’ official embed widgets (srcdoc + `embed.reddit.com` / `platform.twitter.com` scripts, allowlisted in CSP), replacing the frame-blocked Reddit page iframe and the third-party Twitframe intermediary. (Widget rendering needs a browser to confirm visually; parsing is unit-tested in Node.)
- Tests: 50 — merge semantics, SigV4 signing shape/determinism, share lifecycle, rotation preservation, and Node-executed `parseWeb` coverage for 11 URL shapes.

## Retained from 3.4

- **Text-aware “Because you watched”** — the existing tag/source/rating heuristic now also scores title/description token overlap with your recent seeds (stopword-filtered), so recommendations follow topics, not just providers.
- **Cross-provider dedupe** — Library maintenance now also groups likely mirrors of the same video across providers (normalized title + durations within 3 seconds), in addition to exact-URL duplicates.
- **Tag suggestions** — the details dialog suggests tags already used elsewhere in your library that match the item’s title/description; one click appends them.
- **Weekly digest** — the Usage insights dialog ends with a digest: plays this week + top provider, unread new episodes, top-rated Watch Later, items still in progress.
- Tests: 44 — including Node-executed unit tests for the JS tokeniser and digest logic (skipped when Node is absent).

## Retained from 3.3 / 3.2 / 3.1 / 3.0

## Added in 3.3

- **Sync & share dialog** (sidebar ⇄, or command palette) — set a full WebDAV file URL + username/password (stored in the encrypted vault, never shown back), then:
  - **Push now** uploads the encrypted library (`PBKDF2-HMAC-SHA256`, 600k iterations → AEAD cipher; plaintext SHA-256 verified on decrypt).
  - **Pull preview** decrypts server-side in memory and shows counts (items/libraries/queue/history + push timestamp/app version) before you commit to anything.
  - **Replace local with remote** first writes a pre-sync backup to `data/backups/pre-sync-<ts>.json`, then restores.
  - **Conflict guard**: if the remote file’s ETag changed since your last sync, push stops with an explanation until you pull or explicitly overwrite.
  - The sync **passphrase is asked for on every operation and never stored** — losing it means the remote blob is unrecoverable (by design).
- **Vault v2** — versioned tokens (`v2gcm.` AES-256-GCM via `cryptography` if installed, else `v2hmac.` HKDF-separated encrypt-then-MAC from the stdlib). Legacy v1 vault files decrypt transparently and are rewritten as v2 on next save. Sync payloads written with the fallback remain readable on AES-GCM machines and vice versa (AES-GCM payloads need the library to read).
- Diagnostics now reports whether sync is configured; status endpoint never returns the WebDAV password.
- Tests: 42 (vault v1-compat + v2 round-trip + HMAC fallback forced, sync encrypt/decrypt, wrong-passphrase and tamper rejection, endpoint guards).

## Retained from 3.2 / 3.1 / 3.0

## Added in 3.2

- **Offline saves (yt-dlp sidecar)** — press ⬇ in the player bar (or open “Offline saves” in the sidebar). OpenMedia never downloads anything you don’t start: it calls your `yt-dlp` (PATH executable or Python module) with an argv list (no shell), capped at 2 concurrent jobs, and tracks each job in SQLite with progress. Install once with `pip install yt-dlp` (or `brew install yt-dlp`), restart OpenMedia. Files live in `data/downloads/<job>/` on this device, stream back with HTTP Range (seekable), can be played as “Downloaded” library items, cancelled, or deleted. URL validation rejects private/loopback/link-local targets and credentialed URLs. Only save content you’re permitted to keep.
- **Embed-health diagnostics** (Diagnostics → “Check embed health”) — probes all 16 embed origins live and classifies framing from their actual `X-Frame-Options` / CSP `frame-ancestors` headers. Verified Dec 2026: YouTube/Vimeo/TikTok/Instagram/Twitch/Bilibili/Odysee/Niconico/Kick allow framing; **Reddit post pages and media.ccc.de event pages send `SAMEORIGIN`** (blocked — those items fall back to Open externally; ccc search results instead play via direct MP4, see below); X depends on the third-party Twitframe intermediary.
- **Piped instance health-ordering** — on startup a background probe checks configured instances and reorders live ones first (diagnostics lists the order). Dead instances no longer silently break keyless YouTube search; `OPENMEDIA_PIPED` still overrides.
- **Per-provider playback speed** — the speed selector is remembered per source (YouTube, PeerTube, local files, …) in preferences, on top of the global default.
- **Chapter markers** — timestamps in a description (`12:07 Outro`, `1:05:30 Deep dive`) render as a seek strip under the player for native media and YouTube embeds.
- **Media Session position** — lockscreen/OS seek bar reflects live position/duration/rate for native playback.
- **media.ccc.de search fixed** — the frab API moved identity/links from recordings to events (old code produced `/v/None` URLs). Search now returns event pages as source links and plays the direct MP4 recording natively (event pages refuse framing). All five keyless providers (YouTube, Dailymotion, PeerTube, Internet Archive, media.ccc.de) verified live with 12 results each.
- Tests: 33 (download URL validation, argv safety, Range parsing, frame-policy classification, instance ordering, endpoint guards).

- **Follow**: keyless subscription feeds (YouTube via Piped+RSS, PeerTube, Internet Archive), New Episodes inbox with unread badges
- **Hardening**: static allowlist, Host/Origin guards, CSP + security headers, body limits, git-ignored runtime data
- Provider catalog (18 sites) at `/api/providers`, Connect Accounts dialog, encrypted local vault (keys optional)
- Browser Hub, local files/folder import/drag & drop/paste-to-add, playlists, libraries, smart collections, tags, ratings, notes, reminders, bookmarks, Watch Later, history, Continue Watching, queue/shuffle/repeat, session recovery, focus/listening modes, recommendation rail, Surprise Me, backups, import preview, maintenance, command palette, accessibility controls, installable PWA

## Roadmap (see docs/ROADMAP.md)

- **3.3 residuals**: collaborative playlists, OAuth device flows with user-supplied client IDs — S3 transport, share snapshots, merge apply, and vault rotation shipped in 3.5.0
- **4.0 Platform**: packaged desktop builds with signing/auto-update, modularized frontend, instance auto-discovery, DB migrations/pagination, TF-IDF/embeddings-based reco v3, merge-based sync conflicts

## Run and test

Run `run_windows.bat` or `sh run_mac_linux.sh`, then open `http://127.0.0.1:8080`.

Run tests with `python -m unittest discover -s tests`.

Build a shareable release zip (app files only, never your data) with `python package_release.py`.

Note: state-changing API calls require `Content-Type: application/json`; offline saves additionally require yt-dlp installed (see 3.2), and AES-GCM vault/sync payloads require the `cryptography` package if your vault/sync file was written by a machine that had it (`pip install cryptography`) — the stdlib fallback covers machines without it. Everything else works with zero dependencies.

## USP

**One local-first library for local files and the top video sites of the web — no account required, keys optional, data portable.** Details: `docs/MARKET-AUDIT.md` (market, Nov 2026 snapshot); engineering audit + forward roadmap: `docs/ROADMAP.md`.
