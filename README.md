# OpenMedia Lite v3.2.0 — Offline & Playback

The 3.2 milestone adds **optional offline saves via a user-installed yt-dlp sidecar**, an **embed-health diagnostic** that tells you which providers refuse in-app framing, **health-ordered Piped instances**, **per-provider playback-speed memory**, and **chapter markers** parsed from descriptions — on top of 3.1’s subscription feeds and security hardening.

## Added in 3.2

- **Offline saves (yt-dlp sidecar)** — press ⬇ in the player bar (or open “Offline saves” in the sidebar). OpenMedia never downloads anything you don’t start: it calls your `yt-dlp` (PATH executable or Python module) with an argv list (no shell), capped at 2 concurrent jobs, and tracks each job in SQLite with progress. Install once with `pip install yt-dlp` (or `brew install yt-dlp`), restart OpenMedia. Files live in `data/downloads/<job>/` on this device, stream back with HTTP Range (seekable), can be played as “Downloaded” library items, cancelled, or deleted. URL validation rejects private/loopback/link-local targets and credentialed URLs. Only save content you’re permitted to keep.
- **Embed-health diagnostics** (Diagnostics → “Check embed health”) — probes all 16 embed origins live and classifies framing from their actual `X-Frame-Options` / CSP `frame-ancestors` headers. Verified Dec 2026: YouTube/Vimeo/TikTok/Instagram/Twitch/Bilibili/Odysee/Niconico/Kick allow framing; **Reddit post pages and media.ccc.de event pages send `SAMEORIGIN`** (blocked — those items fall back to Open externally; ccc search results instead play via direct MP4, see below); X depends on the third-party Twitframe intermediary.
- **Piped instance health-ordering** — on startup a background probe checks configured instances and reorders live ones first (diagnostics lists the order). Dead instances no longer silently break keyless YouTube search; `OPENMEDIA_PIPED` still overrides.
- **Per-provider playback speed** — the speed selector is remembered per source (YouTube, PeerTube, local files, …) in preferences, on top of the global default.
- **Chapter markers** — timestamps in a description (`12:07 Outro`, `1:05:30 Deep dive`) render as a seek strip under the player for native media and YouTube embeds.
- **Media Session position** — lockscreen/OS seek bar reflects live position/duration/rate for native playback.
- **media.ccc.de search fixed** — the frab API moved identity/links from recordings to events (old code produced `/v/None` URLs). Search now returns event pages as source links and plays the direct MP4 recording natively (event pages refuse framing). All five keyless providers (YouTube, Dailymotion, PeerTube, Internet Archive, media.ccc.de) verified live with 12 results each.
- Tests: 33 (download URL validation, argv safety, Range parsing, frame-policy classification, instance ordering, endpoint guards).

## Retained from 3.1 / 3.0

- **Follow**: keyless subscription feeds (YouTube via Piped+RSS, PeerTube, Internet Archive), New Episodes inbox with unread badges
- **Hardening**: static allowlist, Host/Origin guards, CSP + security headers, body limits, git-ignored runtime data
- Provider catalog (18 sites) at `/api/providers`, Connect Accounts dialog, encrypted local vault (keys optional)
- Browser Hub, local files/folder import/drag & drop/paste-to-add, playlists, libraries, smart collections, tags, ratings, notes, reminders, bookmarks, Watch Later, history, Continue Watching, queue/shuffle/repeat, session recovery, focus/listening modes, recommendation rail, Surprise Me, backups, import preview, maintenance, command palette, accessibility controls, installable PWA

## Roadmap (see docs/ROADMAP.md)

- **3.3 Sync & Share**: optional E2E-encrypted sync (user-supplied WebDAV/S3), share links, collaborative playlists, OAuth device flows with user-supplied client IDs (prerequisite: vetted AEAD vault)
- **3.4 Intelligence**: on-device “more like this”, cross-provider smart dedupe, auto-tagging, weekly digest
- **4.0 Platform**: packaged desktop builds with signing/auto-update, modularized frontend, instance auto-discovery, DB migrations/pagination

## Run and test

Run `run_windows.bat` or `sh run_mac_linux.sh`, then open `http://127.0.0.1:8080`.

Run tests with `python -m unittest discover -s tests`.

Note: state-changing API calls require `Content-Type: application/json`; offline saves additionally require yt-dlp installed (see above) — everything else works without it.

## USP

**One local-first library for local files and the top video sites of the web — no account required, keys optional, data portable.** Details: `docs/MARKET-AUDIT.md` (market, Nov 2026 snapshot); engineering audit + forward roadmap: `docs/ROADMAP.md`.
