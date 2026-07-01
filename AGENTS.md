# AGENTS.md

This file provides guidance to AI agents when working with code in this repository.

## Commands

```bash
# Run the sync script
uv run sync.py login
uv run sync.py inspect --artist "Wild Beasts" --track "Two Dancers"
uv run sync.py sync                                                         # dry-run
uv run sync.py sync --apply
uv run sync.py sync --apply --direction=to-plex
uv run sync.py sync --apply --direction=to-lastfm

# Tests
uv run pytest                                                               # all tests
uv run pytest -m unit                                                       # unit tests only
uv run pytest -m integration                                                # integration tests only
uv run pytest tests/test_unit.py::TestMerge::test_new_on_lfm_adds_to_plex   # single test

# Lint and format
uv run ruff check .
uv run ruff format .
```

## Architecture

The entire project is a single script (`sync.py`) that runs as a `uv` inline script (PEP 723 `# /// script` header). No separate package structure.

### Core data model

Track identity is a normalized `(artist, title)` tuple produced by `_norm()` (casefold + strip). All sets, maps, and state files use this normalized key — never raw strings.

### Sync logic

`merge(lfm, plex, snapshot)` implements a **3-way merge** over three sets:

| in_lfm | in_plex | in_snapshot | action |
| --- | --- | --- | --- |
| ✓ | ✗ | ✗ | `add_plex` |
| ✗ | ✓ | ✗ | `add_lfm` |
| ✗ | ✓ | ✓ | `remove_plex` (LFM authoritative) |
| ✓ | ✗ | ✓ | `re_love_plex` (LFM wins conflict) |
| anything else | | | `no_change` |

Last.fm is authoritative on all conflicts. The snapshot (`~/.config/lastfm_plex_sync/state.json`) records the LFM state at the end of the last `--apply` run.

### Classes

- `LastFm` — wraps `httpx.Client`, paginates `user.getLovedTracks`, throttles to 5 calls/sec, signs write calls with HMAC-MD5 (`_sign()`).
- `Plex` — wraps `plexapi.PlexServer`, maps normalised keys to Track objects in `_track_map` for write-back. "Loved" = `userRating >= PLEX_LOVED_THRESHOLD` (default 8.0); loving sets to `PLEX_LOVED_RATING` (default 10.0).

### Parallelism

- **Fetch phase**: 2-worker `ThreadPoolExecutor` fetches Last.fm and Plex concurrently.
- **Apply phase**: `PLEX_APPLY_WORKERS` (default 8) worker pool. Plex cache is checkpointed every 50 changes to survive mid-run interruption.

### Caching

All cache files live under `~/.config/lastfm_plex_sync/` by default and are configurable via env vars:

| File | Env var | TTL |
| --- | --- | --- |
| `lastfm_cache.json` | `LASTFM_CACHE_FILE` | `LASTFM_CACHE_TTL` (3600s) |
| `plex_cache.json` | `PLEX_CACHE_FILE` | `PLEX_CACHE_TTL` (600s) |
| `inspect_cache.json` | `INSPECT_CACHE_FILE` | `PLEX_CACHE_TTL` |
| `plex_token` | `TOKEN_CACHE` | permanent |
| `state.json` | `STATE_FILE` | written on `--apply` |

After a successful `--apply` run, `lastfm_cache.json` is deleted so the next run re-fetches fresh state.

### Log file

Appended to `/tmp/lastfm_plex_sync.log` on every run (dry or apply). Contains the full action list, summary counts, and the current Plex loved track roster sorted by artist/album/track number.

## Configuration (`.env`)

Required:

- `LASTFM_API_KEY`, `LASTFM_API_SECRET`, `LASTFM_USERNAME`
- `LASTFM_SESSION_KEY` — required for `add_lfm` writes; obtain via `sqlite3 ~/git/mt/mt.db "SELECT * FROM settings WHERE key LIKE '%lastfm%';"`
- Plex: either `PLEX_URL` + `PLEX_TOKEN` (direct), or `PLEX_SERVER_NAME` + cached OAuth token from `sync.py login`

## Tests

Tests use `pytest` with two markers (`unit`, `integration`). Both sets mock all external dependencies — no real network or filesystem access.

- `conftest.py` provides fixtures: `lastfm`, `plex_client`, `plex_section`, `mock_track`, `tmp_state`, `sync_mocks`, `lfm_page`.
- `sync_mocks` wires `cmd_sync` to use mock `LastFm` and `Plex` instances via `monkeypatch`.
- `tmp_state` redirects all cache/state file paths into `tmp_path`.
- `tests/common.py` exports `sync_args()` for building `argparse.Namespace` objects in integration tests.
