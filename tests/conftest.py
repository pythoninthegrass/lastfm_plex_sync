
# pyright: reportMissingImports=false

import pytest
import sync
import threading
from unittest.mock import MagicMock


@pytest.fixture
def lfm_page():
    """Factory: build a user.getLovedTracks response page."""

    def _make(tracks: list[tuple[str, str]], page: int = 1, total_pages: int = 1) -> dict:
        return {
            "lovedtracks": {
                "track": [{"name": title, "artist": {"name": artist}} for artist, title in tracks],
                "@attr": {"page": str(page), "totalPages": str(total_pages)},
            }
        }

    return _make


@pytest.fixture
def mock_track():
    """Factory: build a mock Plex Track with the given attributes."""

    def _make(artist: str, title: str, rating: float | None = None, album: str = "", track_number: int = 0) -> MagicMock:
        t = MagicMock()
        t.grandparentTitle = artist
        t.title = title
        t.userRating = rating
        t.parentTitle = album
        t.index = track_number
        return t

    return _make


@pytest.fixture
def tmp_state(tmp_path, monkeypatch):
    """Redirect STATE_FILE, TOKEN_CACHE, and cache files into a temp directory."""
    state = tmp_path / "state.json"
    token = tmp_path / "plex_token"
    monkeypatch.setattr(sync, "STATE_FILE", state)
    monkeypatch.setattr(sync, "TOKEN_CACHE", token)
    monkeypatch.setattr(sync, "LASTFM_CACHE_FILE", tmp_path / "lastfm_cache.json")
    monkeypatch.setattr(sync, "PLEX_CACHE_FILE", tmp_path / "plex_cache.json")
    monkeypatch.setattr(sync, "LOG_FILE", tmp_path / "sync.log")
    return state, token


@pytest.fixture
def lastfm(tmp_path, monkeypatch):
    """LastFm instance with a mocked HTTP client and test credentials."""
    monkeypatch.setattr(sync, "LASTFM_API_KEY", "test_api_key")
    monkeypatch.setattr(sync, "LASTFM_API_SECRET", "test_secret")
    monkeypatch.setattr(sync, "LASTFM_USERNAME", "testuser")
    monkeypatch.setattr(sync, "LASTFM_SESSION_KEY", "test_sk")
    monkeypatch.setattr(sync, "LASTFM_CACHE_FILE", tmp_path / "lastfm_cache.json")

    lfm = sync.LastFm.__new__(sync.LastFm)
    lfm._client = MagicMock()
    lfm._last_call = 0.0
    lfm._lock = threading.Lock()
    return lfm


@pytest.fixture
def plex_section():
    """Mock Plex MusicSection with an empty track list by default."""
    section = MagicMock()
    section.searchTracks.return_value = []
    return section


@pytest.fixture
def plex_client(tmp_path, plex_section, monkeypatch):
    """Plex instance wrapping a mocked server and section."""
    monkeypatch.setattr(sync, "PLEX_MUSIC_SECTION", "Music")
    monkeypatch.setattr(sync, "PLEX_LOVED_THRESHOLD", 8.0)
    monkeypatch.setattr(sync, "PLEX_LOVED_RATING", 10.0)
    monkeypatch.setattr(sync, "PLEX_CACHE_FILE", tmp_path / "plex_cache.json")

    mock_server = MagicMock()
    mock_server.library.section.return_value = plex_section
    return sync.Plex(mock_server)


@pytest.fixture
def sync_mocks(monkeypatch, tmp_state, mock_track):
    """Wire up all external deps for cmd_sync — returns (mock_lfm, mock_plex)."""
    mock_lfm = MagicMock(spec=sync.LastFm)
    mock_lfm.get_loved_tracks.return_value = set()

    mock_plex = MagicMock(spec=sync.Plex)
    mock_plex.get_loved_tracks.return_value = set()
    mock_plex.find.return_value = mock_track("x", "y")

    monkeypatch.setattr(sync, "LastFm", lambda: mock_lfm)
    monkeypatch.setattr(sync, "_plex_connect", lambda: MagicMock())
    monkeypatch.setattr(sync, "Plex", lambda server: mock_plex)

    return mock_lfm, mock_plex
