#!/usr/bin/env -S uv run --script

# /// script
# requires-python = ">=3.13,<3.14"
# dependencies = [
#     "httpx>=0.27,<1.0",
#     "plexapi>=4.15,<5.0",
#     "python-decouple>=3.8",
# ]
# [tool.uv]
# exclude-newer = "2026-06-30T00:00:00Z"
# ///

# pyright: reportMissingImports=false

"""Bidirectional sync of Last.fm loved tracks and Plex/Plexamp favorites.

Last.fm is authoritative on conflicts. Uses a local snapshot for 3-way merge
so removals propagate correctly in both directions.

Plex "loved" = track.userRating >= PLEX_LOVED_THRESHOLD (default 8.0).
Loving a Plex track sets userRating to PLEX_LOVED_RATING (default 10.0).
Run `inspect` first against a known-hearted track to confirm your server's encoding.

Usage:
    uv run sync.py login                              # Plex OAuth via link.plex.tv
    uv run sync.py inspect "Wild Beasts" "Two Dancers"
    uv run sync.py sync                               # dry-run
    uv run sync.py sync --apply
    uv run sync.py sync --apply --direction=to-plex
    uv run sync.py sync --apply --direction=to-lastfm
"""

import argparse
import hashlib
import json
import logging
import sys
import time
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
ENV_FILE = SCRIPT_DIR / ".env"

if ENV_FILE.exists():
    from decouple import Config, RepositoryEnv

    config = Config(RepositoryEnv(ENV_FILE))
else:
    from decouple import config

LASTFM_API_KEY = config("LASTFM_API_KEY", default="")
LASTFM_API_SECRET = config("LASTFM_API_SECRET", default="")
LASTFM_USERNAME = config("LASTFM_USERNAME", default="")
LASTFM_SESSION_KEY = config("LASTFM_SESSION_KEY", default="")

PLEX_SERVER_NAME = config("PLEX_SERVER_NAME", default="")
PLEX_MUSIC_SECTION = config("PLEX_MUSIC_SECTION", default="Music")
PLEX_URL = config("PLEX_URL", default="")
PLEX_TOKEN = config("PLEX_TOKEN", default="")
PLEX_LOVED_RATING = config("PLEX_LOVED_RATING", default=10.0, cast=float)
PLEX_LOVED_THRESHOLD = config("PLEX_LOVED_THRESHOLD", default=8.0, cast=float)

STATE_FILE = Path(config("STATE_FILE", default=str(Path.home() / ".config" / "lastfm_plex_sync" / "state.json")))
TOKEN_CACHE = Path(config("TOKEN_CACHE", default=str(Path.home() / ".config" / "lastfm_plex_sync" / "plex_token")))
LASTFM_CACHE_FILE = Path(
    config("LASTFM_CACHE_FILE", default=str(Path.home() / ".config" / "lastfm_plex_sync" / "lastfm_cache.json"))
)
PLEX_CACHE_FILE = Path(config("PLEX_CACHE_FILE", default=str(Path.home() / ".config" / "lastfm_plex_sync" / "plex_cache.json")))
INSPECT_CACHE_FILE = Path(
    config("INSPECT_CACHE_FILE", default=str(Path.home() / ".config" / "lastfm_plex_sync" / "inspect_cache.json"))
)
LASTFM_CACHE_TTL = int(config("LASTFM_CACHE_TTL", default=3600))
PLEX_CACHE_TTL = int(config("PLEX_CACHE_TTL", default=300))

LASTFM_BASE_URL = "https://ws.audioscrobbler.com/2.0/"
LASTFM_PAGE_LIMIT = 200
LASTFM_RATE_HZ = 5  # calls/sec

log = logging.getLogger("sync")


def _norm(artist: str, title: str) -> tuple[str, str]:
    """Normalised match key — case-fold + strip, mirrors Rust COLLATE NOCASE."""
    return artist.casefold().strip(), title.casefold().strip()


def _sign(params: dict[str, str], secret: str) -> str:
    """api_sig: sorted key-value concat (excluding 'format') + secret → md5 hex."""
    sig_str = "".join(k + v for k, v in sorted(params.items()) if k != "format")
    sig_str += secret
    return hashlib.md5(sig_str.encode()).hexdigest()


class LastFm:
    def __init__(self) -> None:
        import httpx

        self._client = httpx.Client(timeout=30)
        self._last_call = 0.0

    def _throttle(self) -> None:
        gap = 1.0 / LASTFM_RATE_HZ
        wait = gap - (time.monotonic() - self._last_call)
        if wait > 0:
            time.sleep(wait)
        self._last_call = time.monotonic()

    def _call(self, method: str, params: dict, *, signed: bool = False, post: bool = False) -> dict:
        self._throttle()
        all_params: dict[str, str] = {
            "method": method,
            "api_key": LASTFM_API_KEY,
            "format": "json",
            **{k: str(v) for k, v in params.items()},
        }
        if signed:
            if not LASTFM_SESSION_KEY:
                raise RuntimeError("LASTFM_SESSION_KEY is required for write operations")
            all_params["sk"] = LASTFM_SESSION_KEY
            all_params["api_sig"] = _sign(all_params, LASTFM_API_SECRET)
        r = self._client.post(LASTFM_BASE_URL, data=all_params) if post else self._client.get(LASTFM_BASE_URL, params=all_params)
        r.raise_for_status()
        data = r.json()
        if "error" in data:
            raise RuntimeError(f"Last.fm error {data['error']}: {data.get('message')}")
        return data

    def get_loved_tracks(self, use_cache: bool = True) -> set[tuple[str, str]]:
        """Return set of (artist, title) keys for all loved tracks."""
        if use_cache:
            cached = _load_track_cache(LASTFM_CACHE_FILE, LASTFM_CACHE_TTL)
            if cached is not None:
                log.debug("Last.fm loved: %d tracks from cache", len(cached))
                return cached
        if not LASTFM_USERNAME:
            raise RuntimeError("LASTFM_USERNAME is required")
        loved: set[tuple[str, str]] = set()
        page = 1
        while True:
            data = self._call(
                "user.getLovedTracks",
                {
                    "user": LASTFM_USERNAME,
                    "limit": LASTFM_PAGE_LIMIT,
                    "page": page,
                },
            )
            tracks = data.get("lovedtracks", {}).get("track", [])
            if not tracks:
                break
            for t in tracks:
                artist = t.get("artist", {}).get("name", "")
                title = t.get("name", "")
                if artist and title:
                    loved.add(_norm(artist, title))
            attr = data.get("lovedtracks", {}).get("@attr", {})
            total_pages = int(attr.get("totalPages", 1))
            log.debug("Last.fm loved: page %d/%d (%d so far)", page, total_pages, len(loved))
            if page >= total_pages:
                break
            page += 1
        if use_cache:
            _save_track_cache(LASTFM_CACHE_FILE, loved)
        return loved

    def love(self, artist: str, title: str) -> None:
        self._call("track.love", {"artist": artist, "track": title}, signed=True, post=True)

    def unlove(self, artist: str, title: str) -> None:
        self._call("track.unlove", {"artist": artist, "track": title}, signed=True, post=True)


def _plex_connect():
    """Return a connected PlexServer, using cached OAuth token or direct URL/token."""
    import logging as _logging
    from plexapi.myplex import MyPlexAccount
    from plexapi.server import PlexServer

    # Suppress plexapi's per-URL connection errors; it tries relay/LAN/direct in
    # parallel and logs failures for every URL it can't reach before finding one.
    _logging.getLogger("plexapi").setLevel(_logging.CRITICAL)

    token = PLEX_TOKEN or _load_plex_token()
    if not token:
        raise RuntimeError("No Plex token — run `sync.py login` first")

    # PLEX_URL bypasses relay entirely — use whatever token is available
    if PLEX_URL:
        log.debug("Connecting to Plex directly: %s", PLEX_URL)
        return PlexServer(PLEX_URL, token)

    account = MyPlexAccount(token=token)
    if PLEX_SERVER_NAME:
        return account.resource(PLEX_SERVER_NAME).connect()
    # Pick first available server
    resources = [r for r in account.resources() if r.provides == "server"]
    if not resources:
        raise RuntimeError("No Plex server found on this account")
    if len(resources) > 1:
        print("Multiple Plex servers found:")
        for i, r in enumerate(resources):
            print(f"  [{i + 1}] {r.name}")
        while True:
            choice = input(f"Select server [1-{len(resources)}]: ").strip()
            if choice.isdigit() and 1 <= int(choice) <= len(resources):
                resource = resources[int(choice) - 1]
                print(f"Tip: set PLEX_SERVER_NAME={resource.name!r} in .env to skip this prompt.")
                break
            print(f"  Enter a number between 1 and {len(resources)}.")
    else:
        resource = resources[0]
    return resource.connect()


def _load_plex_token() -> str:
    if TOKEN_CACHE.exists():
        return TOKEN_CACHE.read_text().strip()
    return ""


def _save_plex_token(token: str) -> None:
    TOKEN_CACHE.parent.mkdir(parents=True, exist_ok=True)
    TOKEN_CACHE.write_text(token)


class Plex:
    def __init__(self, plex_server) -> None:
        self._server = plex_server
        self._section = plex_server.library.section(PLEX_MUSIC_SECTION)
        # map normalised (artist, title) -> Track object for write-back
        self._track_map: dict[tuple[str, str], object] = {}

    def get_loved_tracks(self, use_cache: bool = True) -> set[tuple[str, str]]:
        """Return set of (artist, title) keys for tracks with userRating >= threshold."""
        if use_cache:
            cached = _load_track_cache(PLEX_CACHE_FILE, PLEX_CACHE_TTL)
            if cached is not None:
                log.debug("Plex loved: %d tracks from cache", len(cached))
                return cached
        loved: set[tuple[str, str]] = set()
        log.debug("Fetching all tracks from Plex section '%s'…", PLEX_MUSIC_SECTION)
        for track in self._section.searchTracks():
            rating = track.userRating
            if rating is not None and rating >= PLEX_LOVED_THRESHOLD:
                key = _norm(track.grandparentTitle, track.title)
                loved.add(key)
                self._track_map[key] = track
        log.debug("Plex loved: %d tracks (rating >= %.1f)", len(loved), PLEX_LOVED_THRESHOLD)
        if use_cache:
            _save_track_cache(PLEX_CACHE_FILE, loved)
        return loved

    def find(self, artist: str, title: str):
        key = _norm(artist, title)
        if key in self._track_map:
            return self._track_map[key]
        results = self._section.searchTracks(title=title)
        for t in results:
            if _norm(t.grandparentTitle, t.title) == key:
                self._track_map[key] = t
                return t
        return None

    def set_loved(self, track, loved: bool) -> None:
        track.rate(PLEX_LOVED_RATING if loved else 0.0)


def _load_state() -> set[tuple[str, str]]:
    if STATE_FILE.exists():
        raw = json.loads(STATE_FILE.read_text())
        return {tuple(k) for k in raw.get("loved", [])}  # type: ignore[misc]
    return set()


def _save_state(loved: set[tuple[str, str]]) -> None:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps({"loved": sorted(loved)}, indent=2))


def _load_track_cache(path: Path, ttl: int) -> set[tuple[str, str]] | None:
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text())
        if time.time() - data.get("timestamp", 0) < ttl:
            return {tuple(t) for t in data["tracks"]}  # type: ignore[misc]
    except (json.JSONDecodeError, KeyError):
        pass
    return None


def _save_track_cache(path: Path, tracks: set[tuple[str, str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"timestamp": time.time(), "tracks": sorted(tracks)}))


def _load_inspect_cache(artist: str, title: str) -> list[dict] | None:
    if not INSPECT_CACHE_FILE.exists():
        return None
    try:
        store = json.loads(INSPECT_CACHE_FILE.read_text())
        key = f"{artist}|{title}"
        entry = store.get(key)
        if entry and time.time() - entry.get("timestamp", 0) < PLEX_CACHE_TTL:
            return entry["results"]
    except (json.JSONDecodeError, KeyError):
        pass
    return None


def _save_inspect_cache(artist: str, title: str, results: list[dict]) -> None:
    INSPECT_CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
    store: dict = {}
    if INSPECT_CACHE_FILE.exists():
        try:
            store = json.loads(INSPECT_CACHE_FILE.read_text())
        except (json.JSONDecodeError, KeyError):
            pass
    store[f"{artist}|{title}"] = {"timestamp": time.time(), "results": results}
    INSPECT_CACHE_FILE.write_text(json.dumps(store, indent=2))


ARROW = {
    "add_plex": "LFM→Plex  (+)",
    "add_lfm": "Plex→LFM  (+)",
    "remove_plex": "LFM→Plex  (−)  [conflict: LFM authoritative]",
    "re_love_plex": "LFM→Plex  (↺)  [conflict: LFM wins, re-love]",
    "no_change": "no change",
}


def merge(
    lfm: set[tuple[str, str]],
    plex: set[tuple[str, str]],
    snapshot: set[tuple[str, str]],
) -> list[tuple[str, tuple[str, str]]]:
    """3-way merge; returns list of (action, key)."""
    actions = []
    for key in lfm | plex | snapshot:
        in_l = key in lfm
        in_p = key in plex
        in_s = key in snapshot
        if not in_s and in_l and not in_p:
            action = "add_plex"
        elif not in_s and not in_l and in_p:
            action = "add_lfm"
        elif in_s and not in_l and in_p:
            action = "remove_plex"
        elif in_s and in_l and not in_p:
            action = "re_love_plex"
        else:
            action = "no_change"
        actions.append((action, key))
    return actions


def cmd_login(args) -> None:
    from plexapi.myplex import MyPlexAccount, MyPlexPinLogin

    existing = _load_plex_token()
    if existing and not args.force:
        try:
            account = MyPlexAccount(token=existing)
            print(f"Already logged in as: {account.username}")
            return
        except Exception:
            print("Cached token invalid, re-authenticating…")

    pin = MyPlexPinLogin(oauth=True)
    pin.run(timeout=300)
    print(f"\nOpen this URL to authorize:\n  {pin.oauthUrl()}\n")
    print("Waiting for authorization (5 min timeout)…")
    if not pin.waitForLogin():
        print("Login timed out or failed.")
        sys.exit(1)
    _save_plex_token(pin.token)
    account = MyPlexAccount(token=pin.token)
    print(f"Logged in as: {account.username}")
    print(f"Token cached to: {TOKEN_CACHE}")


def cmd_inspect(args) -> None:
    artist = " ".join(args.artist)
    title = " ".join(args.track)
    norm_artist, norm_title = _norm(artist, title)

    cached = _load_inspect_cache(norm_artist, norm_title)
    if cached is not None:
        results = cached
    else:
        plex_server = _plex_connect()
        section = plex_server.library.section(PLEX_MUSIC_SECTION)
        raw = section.searchTracks(title__icontains=title)
        results = [
            {
                "title": t.title,
                "artist": t.grandparentTitle,
                "album": t.parentTitle,
                "userRating": t.userRating,
                "ratingKey": t.ratingKey,
            }
            for t in raw
        ]
        _save_inspect_cache(norm_artist, norm_title, results)

    key = (norm_artist, norm_title)
    matches = [r for r in results if _norm(r["artist"], r["title"]) == key]
    if not matches:
        if results:
            print(f"No exact match for {artist!r} / {title!r}. Plex returned {len(results)} title hit(s):")
            for r in results:
                loved = r["userRating"] is not None and r["userRating"] >= PLEX_LOVED_THRESHOLD
                print(f"  {r['artist']!r} / {r['title']!r}  (userRating={r['userRating']!r}, loved={loved})")
        else:
            print(f"No match found in Plex for: {artist!r} / {title!r}")
        sys.exit(1)
    for r in matches:
        print(f"Title:       {r['title']}")
        print(f"Artist:      {r['artist']}")
        print(f"Album:       {r['album']}")
        print(f"userRating:  {r['userRating']!r}")
        print(f"ratingKey:   {r['ratingKey']}")
        print(f"Loved (>={PLEX_LOVED_THRESHOLD}): {r['userRating'] is not None and r['userRating'] >= PLEX_LOVED_THRESHOLD}")


def cmd_sync(args) -> None:
    direction = args.direction  # "both", "to-plex", "to-lastfm"
    apply = args.apply
    use_cache = not args.no_cache

    lfm_client = LastFm()
    plex_server = _plex_connect()
    plex_client = Plex(plex_server)

    print("Fetching Last.fm loved tracks…")
    lfm_loved = lfm_client.get_loved_tracks(use_cache=use_cache)
    print(f"  {len(lfm_loved)} loved on Last.fm")

    print("Fetching Plex loved tracks…")
    plex_loved = plex_client.get_loved_tracks(use_cache=use_cache)
    print(f"  {len(plex_loved)} loved on Plex")

    snapshot = _load_state()
    print(f"  {len(snapshot)} in last snapshot")

    actions = merge(lfm_loved, plex_loved, snapshot)

    # Filter by direction
    plex_actions = {"add_plex", "remove_plex", "re_love_plex"}
    lfm_actions = {"add_lfm"}

    counts = dict.fromkeys(ARROW, 0)
    unmatched = []

    for action, key in actions:
        if action == "no_change":
            counts["no_change"] += 1
            continue
        counts[action] = counts.get(action, 0) + 1
        artist, title = key
        label = ARROW.get(action, action)

        skip = (action in plex_actions and direction == "to-lastfm") or (action in lfm_actions and direction == "to-plex")

        if skip:
            log.debug("SKIP (direction=%s)  %s  %r / %r", direction, label, artist, title)
            continue

        print(f"  {label}  {artist!r} / {title!r}")

        if not apply:
            continue

        if action == "add_plex" or action == "re_love_plex":
            track = plex_client.find(artist, title)
            if track is None:
                print("    WARNING: not found in Plex, skipping")
                unmatched.append((artist, title))
                continue
            plex_client.set_loved(track, True)

        elif action == "remove_plex":
            track = plex_client.find(artist, title)
            if track is None:
                log.debug("Track not in Plex (already gone?): %r / %r", artist, title)
                continue
            plex_client.set_loved(track, False)

        elif action == "add_lfm":
            if not LASTFM_SESSION_KEY:
                print("    WARNING: LASTFM_SESSION_KEY not set, cannot write to Last.fm")
                continue
            lfm_client.love(artist, title)

    # Summary
    print()
    print("Summary:")
    for k, label in ARROW.items():
        if k != "no_change":
            print(f"  {label}: {counts.get(k, 0)}")
    print(f"  Unchanged: {counts['no_change']}")
    if unmatched:
        print(f"  Unmatched (not in Plex): {len(unmatched)}")

    if apply:
        for f in (LASTFM_CACHE_FILE, PLEX_CACHE_FILE):
            f.unlink(missing_ok=True)
        # New snapshot = everything loved on Last.fm after sync.
        # Last.fm is authoritative, so its post-sync state is the source of truth.
        # Plex-originated additions (add_lfm) are now in Last.fm; removals from
        # either side have been propagated. Re-fetch would be ideal but expensive;
        # instead project: start from lfm_loved, add anything we just loved on LFM.
        added_to_lfm = {key for action, key in actions if action == "add_lfm" and direction != "to-plex"}
        new_state = lfm_loved | added_to_lfm
        _save_state(new_state)
        print(f"\nSnapshot updated → {STATE_FILE}")
    else:
        print("\n(Dry run — pass --apply to write changes)")


def main() -> None:
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(message)s")

    parser = argparse.ArgumentParser(description="Last.fm ⇄ Plex loved-track sync")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_login = sub.add_parser("login", help="Authenticate with Plex via OAuth")
    p_login.add_argument("--force", action="store_true", help="Re-authenticate even if token exists")
    p_login.set_defaults(func=cmd_login)

    p_inspect = sub.add_parser("inspect", help="Print Plex track attributes for a known track")
    p_inspect.add_argument("--artist", nargs="+", required=True)
    p_inspect.add_argument("--track", nargs="+", required=True)
    p_inspect.set_defaults(func=cmd_inspect)

    p_sync = sub.add_parser("sync", help="Sync loved tracks (dry-run by default)")
    p_sync.add_argument("--apply", action="store_true", help="Actually write changes")
    p_sync.add_argument("--direction", choices=["both", "to-plex", "to-lastfm"], default="both")
    p_sync.add_argument("--no-cache", action="store_true", help="Bypass local cache; always fetch fresh")
    p_sync.add_argument("--verbose", action="store_true")
    p_sync.set_defaults(func=cmd_sync)

    args = parser.parse_args()
    if hasattr(args, "verbose") and args.verbose:
        logging.getLogger().setLevel(logging.DEBUG)

    args.func(args)


if __name__ == "__main__":
    main()
