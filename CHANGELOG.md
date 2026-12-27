## [4.9.0] - 2026-12-27

### 🐛 Bug Fixes

- Fix: restore source parsing with verified mirrors and fallbacks, refresh dependencies and bump 4.9.0

- torrent_search/wrapper/parser.py: fix UIndex seed classes/ranges/dedupe, move 1337x to `/search/` + `/trending` with `1337x.la`→`1337x.fi`, switch YTS to `movies-api.accel.li`→`yts.pw` with ISO dates/page URLs, order EZTV mirrors and cap magnets, add Nyaa/SubsPlease/UIndex host rotation, SubsPlease RSS fallback/popular listing, and HTTP retries/validation/redirect hardening.
- torrent_search/wrapper/scraper.py: classify httpx timeouts as timeout and document the 24h stale popular fallback.
- tests/test_parser.py, tests/test_scraper.py: cover mirror rotations, feed/HTML fallbacks, HTTP retries and timeout classification.
- torrent_search/api_server.py, torrent_search/mcp_server.py, torrent_search/static/index.html, torrent_search/wrapper/{api_client,models,telegram_auth}.py: align docs/comments with current source/cache/auth behavior.
- README.md, AGENTS.md, approve.sh: update source/mirror/cache/flag documentation and pairing-code terminology.
- pyproject.toml, uv.lock: bump 4.8.0→4.9.0 and refresh dependencies (FastAPI 0.169, FastMCP 4.2.11, httpx2 2.18.2, ty 1.5.0, uvicorn 0.58).
- dev.sh: run `ty check .` so the parent workspace `ty.toml` does not pull sibling repositories into checks.
- tests/conftest.py: update the `.env` loading comment.

### ⚙️ Miscellaneous Tasks

- Chore: bump deps

## [4.8.0] - 2026-12-09

### 🐛 Bug Fixes

- Fix: restore UIndex parsing after its top-list redesign, add YTS/EZTV mirror rotation, refresh dependencies and bump 4.8.0

- torrent_search/wrapper/parser.py: parse the redesigned UIndex table with exact UTC dates, search its 7-day/30-day/all-time tops, validate mirror JSON for YTS/EZTV, rotate EZTV hosts, share page gathering and drop `_get_first`.
- torrent_search/wrapper/scraper.py: remove the redundant row-count clamp.
- tests/test_parser.py: cover the new UIndex markup/ranges, mirror JSON fallback/rotation, page gathering and non-dict EZTV pages.
- pyproject.toml, uv.lock: bump 4.7.0→4.8.0 and refresh dependencies (FastAPI 0.166, FastMCP 4.2.7, httpx2 2.18.1, ty 1.3.0, uvicorn 0.56).
- CHANGELOG.md, README.md: document the 4.8.0 fixes, mirror rotation and UIndex ranges.

## [4.7.0] - 2026-11-29

### 🚀 Features

- Feat: harden search parsing and auth, improve agent/web UX, vendor UI dependencies, bump 4.7.0

- pyproject.toml, uv.lock: bump 4.6.2→4.7.0, refresh dependencies, drop stale authlib warning filter
- wrapper/models.py, utils.py, parser.py: canonical info hashes, stable IDs, bounded tracker merging, stricter magnets and parser fallbacks
- wrapper/api_client.py, scraper.py: race-safe single-flight, source outcomes, reliable cache-miss resolution, popular deduplication and source filtering
- api_server.py, mcp_server.py, **main**.py, compose.yaml, .env.example: optional MCP Bearer auth, Telegram hardening, CSP/HSTS and remote diagnostics
- static/index.html, static/vendor: improved loading/error/partial UX, restored orbit animation, mobile accessibility and local UI dependencies
- tests: 328 tests with 100% coverage on Python 3.10 and 3.14
- README.md, AGENTS.md, CHANGELOG.md: document security, configuration and release behavior
- .gitignore: ignore local Playwright and test artifacts

### ⚙️ Miscellaneous Tasks

- Chore: update changelog

## [4.6.2] - 2026-11-06

### 🚀 Features

- Feat: cookie-based Telegram sessions, API gating and shareable searches; fix: cache, magnet and client hardening

- api_server.py: HttpOnly `torrent_session` cookie set at pairing approval, legacy Bearer→cookie migration, cookie-aware logout/forward/torrent gating, docs/OpenAPI auth, per-IP rate limits, payload bounds, no-store headers, client shutdown
- mcp_server.py: send API key on REST calls, quote torrent IDs, map 413/429, bound tool inputs, lazy logging
- wrapper/parser.py: full TPB category map + 7 popular top100 feeds, 1337x 6 categories/mirror fallback/40-detail cap, EZTV 2 pages/dedupe, FitGirl title filtering, Nyaa categories, YTS 2 popular pages, base32 magnets, connect retries, 8 MiB cap, CSV/date/counter hardening
- wrapper/{models,api_client,scraper}.py: magnet validation + info-hash dedupe, cache TTL fix, uncapped get_torrent re-search, 5-min synchronous popular refresh, health-based ranking
- wrapper/{utils,telegram_auth}.py: strict prune magnet validation, bounded decompression, session caps (20/chat, 1000 total), rate-limiter key cap, fail-closed corrupt store, fsync
- static/index.html: `?q=` deep links + back/forward, compact search cards at 820px, 2-line filenames with humanized separators, mobile dialog sizing, safe magnet/http/source URLs, aria/keyboard sorting, CDN pins (oat 1.1.0, qrcode 2.0.4, indexed-cache 0.4.4)
- tests: 263 tests, 100% coverage; CI on PRs with coverage gate and read permissions; README/AGENTS/env docs
- pyproject.toml 4.6.1→4.6.2 + direct pydantic/uvicorn/python-dotenv deps; uv.lock refresh; Dockerfile.publish default CMD

### ⚙️ Miscellaneous Tasks

- Chore: update changelog

## [4.6.1] - 2026-10-16

### 🚀 Features

- Feat: fence scraped torrent text as untrusted data in MCP tool output

Filenames, uploaders and categories come from anonymous uploaders and
reach the model verbatim. search_torrents, popular_torrents and
get_torrent now wrap their output in a per-response nonce tag preceded
by a notice to treat it as data, and defang forged copies of the tag.

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>

### 💼 Changes

- Merge pull request #1 from rotemlevi/untrusted-titles

feat: fence scraped torrent text as untrusted data in MCP tool output

### 📚 Documentation

- Docs: clarify untrusted-data fence usage and magnet extraction in MCP tools

- AGENTS.md: rewrite Security considerations and Project overview sections with fence-first emphasis, consolidate auth/link constraints, add module-level navigation
- torrent_search/mcp_server.py: expand \_UNTRUSTED_NOTICE to explicitly permit passing fenced values to user-requested tools (e.g. magnet→forward_torrent), add defang rationale comment, document fence stripping in get_torrent/forward_torrent docstrings

### ⚙️ Miscellaneous Tasks

- Chore: update changelog

## [4.6.0] - 2026-10-16

### 🚀 Features

- Feat: Web UI POPULAR force-refresh (refresh param end-to-end); fix: 1337x mirror rotation, apibay categories, YTS popular sort, exact "No results" marker; refactor: per_source-only popular cache key, simplified single-flight; chore: bump 4.6.0 + uv.lock sync

- torrent_search/wrapper/parser.py: 1337x.la added first in the mirror rotation (1337x.to no longer resolves, Cloudflare mirrors answer 403), apibay category ids accepted as int|str with 208 relabeled "Video - TV shows HD", YTS popular listing sorted by download_count (seeds/peers are silently ignored by the API), "No results" now matched as a standalone marker only
- torrent_search/wrapper/scraper.py: popular_torrents(refresh=True) bypasses the per-source TTL, replaces the entry, cancels an in-flight background refresh, and falls back to the last known-good listing when a refresh fails
- torrent_search/wrapper/api_client.py: popular_torrents(refresh) clears the 2-minute aiocache and rebuilds from the refreshed per-source listings, popular_key_builder keys on per_source only (positional and keyword calls share one entry), dead while-loop removed from \_single_flight
- torrent_search/api_server.py: /torrent/popular gains the refresh query param (default false)
- torrent_search/static/index.html: POPULAR button sends refresh=true on every click (boot keeps using the cached listing), dropped dead bittorrented.com entry from SOURCE_ORDER
- tests/: refresh + stale-fallback coverage in scraper/client/endpoint, apibay int categories and 208 label, YTS sort param regression, no-results filename regression, conftest resets \_last_good_host
- README.md: refresh param documentation, 1337x.la scraping domain, POPULAR caching note
- pyproject.toml: version 4.5.0→4.6.0
- uv.lock: dependency refresh (starlette, pydantic-settings, dnspython, ...)

### ⚙️ Miscellaneous Tasks

- Chore: update changelog

## [4.5.0] - 2026-09-16

### 🚀 Features

- Feat: FastMCP 4 / MCP 2026-07-28 migration, per_source search spread, per-source popular TTL caches, MCP forward_torrent; fix: remote get_torrent JSON magnet; chore: drop paywalled bittorrented source, sanitize examples

- pyproject.toml: unpin fastmcp (`>=3,<4` → unversioned), add direct `httpx2` dependency.
- uv.lock: fastmcp 3.4.7→4.0.4, httpx→httpx2 2.13.0 (+httpcore2), mcp/mcp-types 2.2.0, assorted bumps.
- torrent_search/mcp_server.py: httpx→httpx2, add `forward_torrent` tool (API-key path), remote `get_torrent` now decodes the JSON string body, drop unused `_api_get_text`, synthetic tool example.
- torrent_search/api_server.py: httpx→httpx2, `/torrent/search` gains `per_source` (spread, no implicit global cap; `max_items` default 20 kept), `/forward_telegram` accepts server-to-server callers via API key + explicit `chat_id` (400 when missing).
- torrent_search/wrapper/api_client.py: `search_torrents(per_source=…)` keeps the healthiest N per source before ranking, global cap optional.
- torrent_search/wrapper/scraper.py: per-source popular TTL cache (5 min, coverage-aware, stale-while-refresh, no coverage downgrade); drop bittorrented wiring.
- torrent_search/wrapper/models.py: URL-safe torrent ids (base64url for unsafe source/ref parts).
- torrent_search/wrapper/parser.py: httpx→httpx2, remove paywalled bittorrented parser/rows.
- torrent_search/static/index.html: clickable brand title → `/` with focus ring, 429 warning toast, sort persistence via `localStorage.ts_sort`, mobile breakpoint toggles accordion classes without re-render.
- tests: httpx2 rename, new regressions (per_source spread, lowercase enforcement, unsafe-id round-trip, per-source cache, forward auth, JSON magnet, sessionless/legacy eras), conftest popular-cache reset + refresh-task cancel, removed bittorrented tests, synthetic placeholders.
- README.md / AGENTS.md: document `2026-07-28` + legacy negotiation, `forward_torrent`, magnet round-trip flow, `per_source`, workers cache note; backlog → conventions (tracking moved to Kaneo).

### ⚙️ Miscellaneous Tasks

- Chore: update changelog
- Chore: update cover image

## [4.4.1] - 2026-09-09

### 🚀 Features

- Feat: add AGENTS.md with project overview, setup, testing, and architecture notes

- Document project structure, setup commands, and deployment workflow for AI agents
- Capture testing standards: 100% coverage gate, hermetic env fixture, playwright-cli verification protocol
- List security considerations: 30-day session purge, Bearer-gated /forward_telegram, source-page URL validation
- Track architecture decisions and backlog items across backend, frontend, MCP/API, infra, performance, and config domains

### ⚙️ Miscellaneous Tasks

- Chore: update changelog
- Chore: bump deps, silence BlockingPortal deprecation, drop TRACKING.md refs

- uv.lock: routine bumps — anyio 4.14.2→4.15.1, caio 0.12.2→0.12.4, cachetools 7.1.7→7.1.8, cyclopts 4.23.3→4.25.0, griffelib 2.2.0→2.3.0 (plus transitive wheel updates)
- pyproject.toml: ignore `BlockingPortal alias is deprecated` DeprecationWarning in pytest (anyio 4.15 fallout)
- AGENTS.md: remove stale TRACKING.md references from verification and approve.sh notes
- Chore: update deps and cleanup

## [4.4.0] - 2026-08-30

### 🚀 Features

- Feat: enrich torrent metadata and optimize result freshness

- Add validated source-page URLs for Pirate Bay, 1337x, Nyaa, FitGirl,
  SubsPlease, and UIndex results
- Preserve full ISO timestamps when sources provide time information while
  retaining date-only values where appropriate
- Display source-page links and localized timestamps across search results,
  popular tiles, and Telegram forwarding details
- Keep searches uncached so newly published torrents appear immediately while
  continuing to coalesce identical concurrent requests
- Bound the one-hour magnet lookup cache to 5,000 entries and evict the oldest
  records when capacity is exceeded
- Limit 1337x detail-page requests before fetching popular-result metadata to
  reduce unnecessary network work
- Keep magnet links available internally for lookups while honoring
  INCLUDE_LINKS for MCP response exposure
- Replace URL-safe Telegram pairing tokens with shorter 16-character
  alphanumeric codes for easier manual entry and deep-link handling
- Reduce off-screen Web UI rendering and pause hidden loading animations
- Update tests, source documentation, API behavior notes, and package metadata
  for the 4.4.0 release

### ⚙️ Miscellaneous Tasks

- Chore: update changelog

## [4.3.3] - 2026-08-29

### 🚀 Features

- Feat: load dotenv in **init**, polish webapp UI/UX and tool docstrings

- torrent_search/**init**.py: load_dotenv() at package level (moved from mcp_server.py)
- mcp_server.py: drop load_dotenv import, remove pruned-magnet rewrite instructions from search_torrents/get_torrent docstrings, clarify authorize_webapp/torrent_webapp flows (user sends prompt to agent, not paste code; agent calls authorize_webapp; 5min expiry)
- static/index.html: interactive gradient pairing gate (pointer-driven radial layers

### ⚙️ Miscellaneous Tasks

- Chore: update changelog

## [4.3.2] - 2026-08-28

### 🐛 Bug Fixes

- Fix: allow multiple sessions per chat id, purge expired sessions at startup

- TelegramAuthStore: switch from chat_id->token_hash to token_hash->chat_id mapping, enabling multiple browsers per user
- add_session: no longer replaces existing token for same chat id
- remove_token: revokes only the specified session, leaving others intact
- startup purge: drop sessions older than SESSION_TTL_SECONDS (30 days)
- create authorized_tokens.json if missing (fail closed on write errors)

### ⚙️ Miscellaneous Tasks

- Chore: update changelog

## [4.3.1] - 2026-08-27

### 🐛 Bug Fixes

- Fix: relax rate limits, clarify webapp auth flow in tool docstrings

- challenge/register/poll limiters raised to 60/30/300 per minute (from 5/10/60)
- authorize_webapp: explain code comes from user's Telegram message after QR/button action, stress user must return to webapp tab to complete pairing
- torrent_webapp: detail pairing dialog (QR, buttons), clarify user sends login message to bot (not paste code), correct 5min expiry

### ⚙️ Miscellaneous Tasks

- Chore: update changelog

## [4.3.0] - 2026-08-27

### 🚀 Features

- Feat: agent relay forwarding, pairing gate redesign, dialog polish

- /forward_telegram: agent mode (AGENT_RELAY_URL + AGENT_RELAY_TOKEN) POSTs
  torrents to an HTTP relay instead of the Bot API; /telegram/session exposes
  agent_name; relay failure maps to 502
- .env.example: reorganized, agent relay vars, PRUNE_MAGNET_LINKS=true,
  INCLUDE_LINKS=false default
- Web UI: fullscreen black pairing gate (hide masthead/footer), fixed theme
  colors, dropped Lato font, spacing fallback vars, dialog full-bleed header
  band, uniform modal buttons, QR panel gaps, dialog width/max-height scroll
- pairing challenge TTL 10min -> 5min
- tests: agent relay (success + 502), hermetic env fixture pins relay vars,
  agent_name assertions; new ARCHI_TODO.md backlog

### ⚙️ Miscellaneous Tasks

- Chore: update changelog

## [4.2.0] - 2026-08-27

### 🚀 Features

- Feat: v4.1.0 - drop playwright/crawl4ai for apibay API, telegram pairing auth, api-mode rename, web UI redesign
  Covers: fastapi_server→api_server (--mode api), TPB switched from HTML scraping to apibay.org, new Telegram pairing flow (challenge/poll/register/logout endpoints, session tokens, telegram_auth.py, approve.sh), new MCP tools authorize_webapp/torrent_webapp, TORRENT_SEARCH_API_KEY/WEBUI_URL envs, revamped web UI (dark/light, per-source tiles), popular_torrents default 20 + per_source=None, source aliasing to public domains, 100% coverage gate in dev.sh.
- Feat: QR pairing/forward popups with countdown, gated telegram magnet pruning, header/loader polish

- pairing popup: deep-link QR, -OR-, single-row actions, centered MM:SS countdown auto-resetting at expiry (no bot name/plain code)
- forward popup mirrors pairing layout w/ Copy Message; PRUNE_MAGNET_LINKS=true prunes every telegram path (popup draft + /forward_telegram), copy/magnet keep originals
- auth draft message: "Authorize {code} for Torrent Search"; forward draft: "Download this torrent: <magnet>"
- masthead buttons: lock green/red by auth state, constant sky-blue theme chip
- loader: theme-aware orbit ring colors (visible in light mode); compact chips prevent row wraps
- fix v4.1.0 Dockerfile crash-loop (missing ENV PATH)

### ⚙️ Miscellaneous Tasks

- Chore: update changelog

## [4.0.1] - 2026-08-25

### 🐛 Bug Fixes

- Fix: telegram popup preserves prefill, add footer, v4.0.1

- telegram button opens themed confirm dialog firing tg://resolve directly,
  fixing mobile apps dropping the ?text= draft on automatic t.me handoff
- popup actions: Open in Telegram, t.me fallback (new tab), Close,
  with hint when the app doesn't open
- footer bar: MIT license + 2026 Philogicae (left), GitHub repo link (right)
- README: retitle to "Torrent Search MCP/API/WebUI", normalize dashes

### 📚 Documentation

- Docs: replace Glama badge with web UI screenshot in README

### ⚙️ Miscellaneous Tasks

- Chore: update changelog

## [4.0.0] - 2026-08-24

### 🚀 Features

- Feat: uindex source, popular torrents, web UI at /, dual-mode MCP, magnet-only

Sources:

- add uindex.org (top list w/ inline magnets; search path is CF-blocked)
- nyaa popular via HTML table (RSS ignores sort); x1337 comma-safe counts

Features:

- popular_torrents: MCP tool + GET /torrent/popular (per-source caps)
- GET /: dark terminal-style web UI (search, sorting, magnet copy),
  served minified + gzip; Telegram button via TELEGRAM_BOT_HANDLE
- GET /sources; available_sources: resource -> tool; Annotated schemas on all tools
- MCP dual-mode: standalone or REST proxy via TORRENT_SEARCH_API_URL
- compose: torrent-search-api (:8000) + torrent-search-mcp (:8001, proxies api),
  shared network, one-shot build container
- crawler kept warm w/ idle auto-shutdown (CRAWLER_IDLE_TIMEOUT=120)

Changes:

- search max_items default 20 (global seed-sorted cap); cache TTL 5min -> 2min
- remove .torrent flow (FOLDER_TORRENT_FILES, torrent_file, volume, health route)
- dev.sh: prettier for static/, pytest workers 3 -> 2

Fixes:

- keep stdout clean for stdio MCP; Windows-safe geteuid
- aiocache key collisions (fn-scoped, kwarg-aware); tolerant id split ("-", 3)
- x1337 comma counts; frozen-clock date test

### ⚙️ Miscellaneous Tasks

- Chore: update changelog

## [3.0.1] - 2026-08-10

### 🐛 Bug Fixes

- Fix: CLI entry point script name

### ⚙️ Miscellaneous Tasks

- Chore: update changelog

## [3.0.0] - 2026-08-10

### 🚀 Features

- Feat: v3.0.0 - multi-source refactor, CLI mode, and full test suite

Sources:

- Add 7 new sources via parser.py: yts.mx, apibay.org, eztvx.to,
  fitgirl-repacks.site, subsplease.org, bittorrented.com, 1337x.to
- New SourceParser protocol; parsers normalize to a shared CSV contract
- Replace browser crawling with lightweight HTTP/JSON/RSS where possible
- Parallel scraping via asyncio.gather; mirror rotation for yts/1337x
- Dynamic tracker enrichment from ngosang/trackerslist with static fallback
- EZTV: client-side token filtering against browse list (no search API)

Scraper/parser:

- Split parsing logic out of scraper.py into parser.py
- Log source failures (logger.warning) instead of silent suppress
- Drop no-op retry loop in search_torrents (retried identical data)
- extract_torrents: refresh overflow comment to reference crawled HTML

CLI/entry points:

- Add --mode cli for direct command-line search via TorrentSearchApi.cli
- Rename cli() -> main(); accept positional query arg
- Default Docker CMD changed from sse to http

Tests:

- Add 95 tests across 9 files (parser, scraper, api_client, models,
  mcp_server, fastapi_server, main, utils, conftest)
- Move tests from torrent_search/ to top-level tests/; delete old test file

Tooling/CI:

- Split CI into lint (ruff, ty) and tests (pytest-xdist + coverage) jobs
- Add pytest-cov, pytest-xdist to dev deps; configure pytest in pyproject
- Delete mypy.ini and pytest.ini (consolidated into pyproject.toml)
- dev.sh: set -euo pipefail, parallel pytest with coverage

Misc:

- Pin fastmcp>=3,<4; bump version 2.4.0 -> 3.0.0
- Update README, .env.example, FastAPI docstring for new sources
- Bump LICENSE year to 2026; sort **all** in **init**.py

### ⚙️ Miscellaneous Tasks

- Chore: update changelog

## [2.4.0] - 2026-07-13

### 🚀 Features

- Feat: drop fr torrent sources, upgrade to Python 3.14

- Remove fr-torrent-search-mcp dependency and all French source (YggTorrent/La Cale) integration from api_client, scraper, compose.yaml, env.example, and docs
- Upgrade base images and CI to Python 3.14
- Replace uv sync --locked with --frozen everywhere
- Add CI concurrency group w/ cancel-in-progress, bump actions/checkout to v7, split ruff format/lint steps
- Remove max_chars truncation from parse_result

### ⚙️ Miscellaneous Tasks

- Chore: update changelog
- Chore: upgrade base images from Debian Bookworm to Trixie

## [2.3.3] - 2026-04-30

### ⚙️ Miscellaneous Tasks

- Chore: update changelog with v2.3.2 release notes
- Chore: update deps

## [2.3.2] - 2026-04-18

### 📚 Documentation

- Docs: update README with YggTorrent re-enablement and fix list numbering

### ⚙️ Miscellaneous Tasks

- Chore: update changelog
- Chore: bump version to 2.3.2 and refactor scraper parsing logic

## [2.3.1] - 2026-03-08

### ⚙️ Miscellaneous Tasks

- Chore: update changelog with v2.3.0 release notes
- Chore: bump version to 2.3.1 and update ygg-api Docker image source

## [2.3.0] - 2026-03-06

### 🚀 Features

- Feat: bump version to 2.3.0 with YggTorrent re-enablement via ygg-api

### ⚙️ Miscellaneous Tasks

- Chore: update changelog with v2.2.0 release notes

## [2.2.0] - 2026-03-04

### 🐛 Bug Fixes

- Fix: bump version to 2.2.0 with La Cale API key support and YggTorrent deprecation

### ⚙️ Miscellaneous Tasks

- Chore: update changelog with v2.1.0 release notes

## [2.1.0] - 2026-02-05

### 🐛 Bug Fixes

- Fix: deprecate La Cale tracker and upgrade GitHub Actions dependencies

### ⚙️ Miscellaneous Tasks

- Chore: update changelog with v2.0.3 release notes

- Add v2.0.3 section documenting search improvements and scraper fixes
- Document typo fix in search_torrents docstring
- Document query construction and ranking improvements
- Document lowercase conversion of search queries
- Document rename of compile import to re_compile
- Document ThePirateBay category filter addition
- Document standalone scraper test script addition

## [2.0.3] - 2026-01-18

### ⚙️ Miscellaneous Tasks

- Chore: update changelog with v2.0.2 release notes and improve formatting

- Add v2.0.2 section documenting changelog format changes and CLI output improvements
- Add blank lines between version sections for better readability throughout changelog
- Document switch from conventional commits to full message parsing
- Document consolidation of CLI output and removal of redundant debug prints
- Chore: bump version to 2.0.3 with search improvements and scraper fixes

- Update version from 2.0.2 to 2.0.3 in pyproject.toml
- Fix typo in search_torrents docstring: "Perfom" → "Perform"
- Improve query construction guidelines and result ranking criteria in docstring
- Force lowercase conversion of search queries in API client
- Rename `compile` import to `re_compile` to avoid shadowing builtin
- Add category filter to ThePirateBay search URL
- Add standalone scraper test script for debugging

## [2.0.2] - 2026-01-15

### ⚙️ Miscellaneous Tasks

- Chore: update changelog format and disable conventional commits in cliff.toml

- Regenerate CHANGELOG.md with detailed commit message bodies
- Switch from conventional commits to full message parsing
- Change "Other" category to "Changes" in commit parser
- Remove markdown formatting from changelog header
- Chore: bump version to 2.0.2 and improve CLI output formatting

- Update version from 2.0.1 to 2.0.2 in pyproject.toml
- Remove redundant debug prints for sources and torrent count
- Consolidate CLI output into single formatted line showing excluded sources, found sources, and torrent count

## [2.0.1] - 2026-01-13

### ⚙️ Miscellaneous Tasks

- Chore: release version 2.0.0 with La Cale tracker support and API improvements
- Chore: bump version to 2.0.1 with configuration and testing improvements

- Rename `YGG_BASE_URL` to `YGG_LOCAL_API` for clarity
- Remove unused `LA_CALE_TRACKER` environment variable
- Clean up cliff.toml changelog template formatting
- Add `YGG_LOCAL_API` to docker-compose environment
- Parallelize torrent searches using asyncio gather
- Fix source filtering logic and improve CLI output
- Enhance regex patterns for better torrent data extraction
- Update tests with separate cases for ThePirateBay and Nyaa

## [2.0.0] - 2026-01-12

### 📚 Documentation

- Docs: update README and changelog for La Cale tracker support and API changes

- Add La Cale as fourth supported tracker alongside ThePirateBay, Nyaa, and YggTorrent
- Update configuration section to include La Cale passkey and YggTorrent username/password
- Document consolidated API endpoints: `/torrent/search` and `/torrent/{torrent_id}`
- Remove references to deprecated `get_torrent_info` tool
- Add `data://torrent_sources` resource documentation
- Update MCP client configuration examples with

### ⚙️ Miscellaneous Tasks

- Chore: update changelog for v1.11.2 release with lxml system dependencies
- Chore: major refactor to v2.0.0 with multi-tracker support and API improvements

- Add LaCale tracker configuration alongside YggTorrent
- Replace mypy with ty for type checking across CI and dev workflows
- Rename API endpoints: `/torrents/search` → `/torrent/search`, merge detail/download endpoints
- Consolidate `get_torrent_details()` and `get_magnet_link_or_torrent_file()` into single `get_torrent()` method
- Remove `prepare_search_query` tool, integrate query preparation into `search_torrents`

## [1.11.2] - 2025-11-28

### ⚙️ Miscellaneous Tasks

- Ci: add system dependencies for lxml and bump version to 1.11.2

## [1.11.1] - 2025-09-30

### ⚙️ Miscellaneous Tasks

- Chore: bump version from 1.11.0 to 1.11.1
- Chore: bump version to 1.11.1 and update changelog

## [1.11.0] - 2025-08-25

### ⚙️ Miscellaneous Tasks

- Chore: update dependencies
- Chore: update changelog for v1.11.0 release with dependency updates

## [1.10.2] - 2025-08-16

### ⚙️ Miscellaneous Tasks

- Chore: update deps
- Chore: update changelog for v1.10.2 release with dependency updates

## [1.10.0] - 2025-08-06

### ⚙️ Miscellaneous Tasks

- Ci: add Docker Hub publishing workflow and container configuration
- Chore: update changelog for v1.10.0 release with Docker Hub workflow

## [1.9.2] - 2025-08-04

### ⚙️ Miscellaneous Tasks

- Chore: update dependencies
- Chore: update changelog for v1.9.2 release

## [1.9.1] - 2025-07-20

### ⚙️ Miscellaneous Tasks

- Chore: downgrade crawl4ai to 0.6.3 and remove unused dependencies
- Chore: downgrade crawl4ai to 0.6.3 and cleanup dependencies

## [1.9.0] - 2025-07-20

### 🚀 Features

- Feat: update search query preparation and result prioritization logic

### 📚 Documentation

- Docs: update changelog for v1.9.0 with search improvements and dependency updates

### ⚙️ Miscellaneous Tasks

- Chore: update aiohttp from 3.12.13 to 3.12.14 and adjust Python version requirements

## [1.8.2] - 2025-07-06

### 🚀 Features

- Feat: add empty results handling in torrent search response

### 📚 Documentation

- Docs: update changelog for v1.8.2 with empty results handling and workflow optimizations

### ⚙️ Miscellaneous Tasks

- Ci: optimize GitHub Actions workflow with uv caching and tag-based releases

## [1.8.1] - 2025-07-03

### 🐛 Bug Fixes

- Fix: handle torrent file download failures and improve filepath handling

### 📚 Documentation

- Docs: add changelog entries for v1.8.0 release
- Docs: add changelog entries for v1.8.1 release with bug fixes and documentation updates

## [1.8.0] - 2025-07-02

### 🚀 Features

- Feat: add support for downloading torrent files as alternative to magnet links

### 🐛 Bug Fixes

- Fix: handle case-insensitive INCLUDE_MAGNET_LINKS env var and make YggTorrent optional
- Fix: update dependencies, fix tests, update readme instructions

### 🚜 Refactor

- Refactor: optimize Dockerfile with multi-stage builds and improved caching

### 📚 Documentation

- Docs: update tool names and descriptions to be more generic and consistent
- Docs: update installation instructions and default server configurations

## [1.7.0] - 2025-06-26

### 🚜 Refactor

- Refactor: rename get_torrent_details to get_torrent_info for consistency

### 📚 Documentation

- Docs: update changelog for v1.7.0 with renamed torrent function

## [1.6.0] - 2025-06-24

### ⚙️ Miscellaneous Tasks

- Chore: upgrade dependencies including fastmcp to 2.9.0 and litellm to 1.73.1
- Chore: update changelog for v1.6.0 with dependency upgrades

## [1.5.0] - 2025-06-22

### 🚀 Features

- Feat: add prepare_search_query tool

### ⚙️ Miscellaneous Tasks

- Chore: update dependencies and changelog for version 1.4.1
- Chore: update dependencies (numpy 2.3.1, litellm 1.73.0, hf-xet 1.1.5)
- Chore: update changelog for v1.5.0 with new search query tool and dependency updates

## [1.4.1] - 2025-06-19

### ⚙️ Miscellaneous Tasks

- Chore: update litellm to 1.72.6.post2 and ygg-torrent-mcp to 1.5.0

## [1.4.0] - 2025-06-19

### 🚀 Features

- Feat: implement caching and base62 compression for torrent IDs

### ⚙️ Miscellaneous Tasks

- Chore: bump version to 1.4.0 for caching and base62 compression features

## [1.3.0] - 2025-06-17

### 🚜 Refactor

- Refactor: rework on api/mcp logic to simplify params, optimize prompts, and reduce overall token consumption
- Refactor: simplify Dockerfile by using single-stage build

### 📚 Documentation

- Docs: update changelog for v1.3.0 with API refactoring and dependency updates

### ⚙️ Miscellaneous Tasks

- Chore: update ygg dependencies and version

## [1.2.0] - 2025-06-17

### 🚀 Features

- Feat: implement torrent caching and unified torrent ID system across sources [wrapper]
- Feat: implement torrent caching and unified torrent ID system across sources [servers]

### 💼 Changes

- Minor fixes

### 📚 Documentation

- Docs: update changelog for v1.2.0 with caching and unified torrent ID features

### 🧪 Testing

- Tests: add max_items parameter to search_torrents tool

### ⚙️ Miscellaneous Tasks

- Chore: bump version from 1.1.4 to 1.2.0

## [1.1.4] - 2025-06-15

### 🚜 Refactor

- Refactor: simplify MCP server with default sources and improve search guidelines

### 📚 Documentation

- Docs: update changelog for v1.1.4 with refactoring changes

## [1.1.3] - 2025-06-15

### 🚀 Features

- Feat: update server instructions and improve torrent search API documentation

### 🐛 Bug Fixes

- Fix: typo
- Fix: suppress crawl4ai deprecation warnings and reorder imports

### 📚 Documentation

- Docs: update changelog for v1.1.3 with new features and bug fixes

## [1.1.2] - 2025-06-13

### 🐛 Bug Fixes

- Fix: update badge URLs with proper cache control parameters

### 📚 Documentation

- Docs: add uv, Python version and CI status badges to README
- Docs: add project badges and update dependencies in README

### ⚙️ Miscellaneous Tasks

- Chore: update dependencies and remove unused requirements

## [1.1.1] - 2025-06-12

### 🚀 Features

- Feat: add root user detection for playwright driver installation with dependencies

### 💼 Changes

- Changelog 1.1.1

## [1.1.0] - 2025-06-12

### 🚀 Features

- Feat: add type hints and improve code quality with mypy

### 📚 Documentation

- Docs: add glama.json and update README with no-sudo MCP server config

### ⚙️ Miscellaneous Tasks

- Chore: bump version to 1.1.0
- Chore: update CHANGELOG for v1.1.0 with type hints and documentation improvements

## [1.0.0] - 2025-06-11

### 🚀 Features

- Feat: wrapper
- Feat: mcp server + fastapi
- Feat: tests
- Feat: docker setup

### 💼 Changes

- Init
- Pyproject setup

### 📚 Documentation

- Docs: readme + .env.example
- Docs: add CHANGELOG.md to track project changes and releases

### ⚙️ Miscellaneous Tasks

- Ci: add playwright installation and update build process with uv
