"""Unit tests for pure functions and class methods — no network, no real filesystem."""

import pytest
import sync
from unittest.mock import MagicMock


def _http_ok(data: dict) -> MagicMock:
    r = MagicMock()
    r.json.return_value = data
    r.raise_for_status.return_value = None
    return r


@pytest.mark.unit
class TestNorm:
    def test_case_folds(self):
        assert sync._norm("The Beatles", "Hey Jude") == ("the beatles", "hey jude")

    def test_strips_whitespace(self):
        assert sync._norm("  Björk  ", "  Jóga  ") == ("björk", "jóga")

    def test_already_lower(self):
        assert sync._norm("radiohead", "true love waits") == ("radiohead", "true love waits")

    def test_unicode_casefold(self):
        # casefold is more aggressive than lower() for some Unicode characters
        assert sync._norm("BJÖRK", "JÓGA") == ("björk", "jóga")

    def test_returns_tuple(self):
        result = sync._norm("x", "y")
        assert isinstance(result, tuple) and len(result) == 2


@pytest.mark.unit
class TestSign:
    def test_basic(self):
        # md5("api_keytest_keymethodauth.getTokentest_secret")
        # Verified against the Rust test vector in lastfm/signature.rs
        params = {"method": "auth.getToken", "api_key": "test_key"}
        assert sync._sign(params, "test_secret") == "6cfa1f81f85e59104673832f2a555441"

    def test_excludes_format_key(self):
        params = {"method": "auth.getToken", "api_key": "test_key", "format": "json"}
        assert sync._sign(params, "test_secret") == "6cfa1f81f85e59104673832f2a555441"

    def test_sorted_concatenation(self):
        # md5("api_keyabc123artistTest Artistmethodtrack.scrobbletrackTest Tracksecret123")
        params = {
            "track": "Test Track",
            "artist": "Test Artist",
            "method": "track.scrobble",
            "api_key": "abc123",
        }
        assert sync._sign(params, "secret123") == "096846546dbe116e83f2ceb679892045"

    def test_with_session_key(self):
        # md5("api_keytest_keyartistArtist Namemethodtrack.scrobbleskssession_key_123timestampl1234567890trackTrack Nametest_secret")
        # Verified: c28d80ed34429217b843d790ea55d9ca
        params = {
            "method": "track.scrobble",
            "api_key": "test_key",
            "sk": "session_key_123",
            "artist": "Artist Name",
            "track": "Track Name",
            "timestamp": "1234567890",
        }
        assert sync._sign(params, "test_secret") == "c28d80ed34429217b843d790ea55d9ca"

    def test_returns_32_char_lowercase_hex(self):
        sig = sync._sign({"a": "b"}, "c")
        assert len(sig) == 32
        assert sig == sig.lower()
        assert all(c in "0123456789abcdef" for c in sig)

    def test_empty_params_hashes_only_secret(self):
        import hashlib

        sig = sync._sign({}, "mysecret")
        assert sig == hashlib.md5(b"mysecret").hexdigest()


@pytest.mark.unit
class TestMerge:
    A = ("radiohead", "true love waits")
    B = ("bjork", "joga")

    def _actions(self, lfm, plex, snap) -> dict:
        return {key: action for action, key in sync.merge(lfm, plex, snap)}

    def test_new_on_lfm_adds_to_plex(self):
        assert self._actions({self.A}, set(), set())[self.A] == "add_plex"

    def test_new_on_plex_adds_to_lfm(self):
        assert self._actions(set(), {self.A}, set())[self.A] == "add_lfm"

    def test_removed_on_lfm_removes_from_plex(self):
        # Was in snapshot + Plex, gone from LFM → LFM authoritative, remove from Plex
        assert self._actions(set(), {self.A}, {self.A})[self.A] == "remove_plex"

    def test_removed_on_plex_reloves_plex(self):
        # Was in snapshot + LFM, gone from Plex → conflict, LFM wins, re-love on Plex
        assert self._actions({self.A}, set(), {self.A})[self.A] == "re_love_plex"

    def test_agree_loved_no_snapshot(self):
        assert self._actions({self.A}, {self.A}, set())[self.A] == "no_change"

    def test_agree_loved_with_snapshot(self):
        assert self._actions({self.A}, {self.A}, {self.A})[self.A] == "no_change"

    def test_agree_removed_drops_from_snapshot(self):
        # Both sides removed it; was in snapshot — drop silently
        assert self._actions(set(), set(), {self.A})[self.A] == "no_change"

    def test_empty_inputs(self):
        assert sync.merge(set(), set(), set()) == []

    def test_multiple_independent_tracks(self):
        actions = self._actions({self.A}, {self.B}, set())
        assert actions[self.A] == "add_plex"
        assert actions[self.B] == "add_lfm"

    def test_all_keys_covered(self):
        lfm = {self.A}
        plex = {self.B}
        snap = {("lcd soundsystem", "all my friends")}
        actions = self._actions(lfm, plex, snap)
        assert set(k for _, k in sync.merge(lfm, plex, snap)) == lfm | plex | snap


@pytest.mark.unit
class TestState:
    def test_load_missing_returns_empty(self, tmp_state):
        assert sync._load_state() == set()

    def test_round_trip(self, tmp_state):
        tracks = {("radiohead", "true love waits"), ("bjork", "joga")}
        sync._save_state(tracks)
        assert sync._load_state() == tracks

    def test_creates_parent_dirs(self, tmp_path, monkeypatch):
        deep = tmp_path / "a" / "b" / "state.json"
        monkeypatch.setattr(sync, "STATE_FILE", deep)
        sync._save_state({("x", "y")})
        assert deep.exists()

    def test_persists_as_json(self, tmp_state):
        state_file, _ = tmp_state
        sync._save_state({("x", "y")})
        import json

        raw = json.loads(state_file.read_text())
        assert "loved" in raw


@pytest.mark.unit
class TestTokenCache:
    def test_load_missing_returns_empty_string(self, tmp_state):
        assert sync._load_plex_token() == ""

    def test_round_trip(self, tmp_state):
        sync._save_plex_token("mytoken123")
        assert sync._load_plex_token() == "mytoken123"

    def test_strips_whitespace_on_load(self, tmp_state):
        _, token_path = tmp_state
        token_path.write_text("  mytoken  \n")
        assert sync._load_plex_token() == "mytoken"

    def test_creates_parent_dirs(self, tmp_path, monkeypatch):
        deep = tmp_path / "a" / "b" / "plex_token"
        monkeypatch.setattr(sync, "TOKEN_CACHE", deep)
        sync._save_plex_token("tok")
        assert deep.exists()


@pytest.mark.unit
class TestLastFmCall:
    def test_get_by_default(self, lastfm):
        lastfm._client.get.return_value = _http_ok({"ok": True})
        lastfm._call("some.method", {})
        assert lastfm._client.get.called
        assert not lastfm._client.post.called

    def test_post_when_requested(self, lastfm):
        lastfm._client.post.return_value = _http_ok({"ok": True})
        lastfm._call("some.method", {}, post=True)
        assert lastfm._client.post.called
        assert not lastfm._client.get.called

    def test_injects_standard_params(self, lastfm):
        lastfm._client.get.return_value = _http_ok({})
        lastfm._call("user.getInfo", {"user": "bob"})
        _, kwargs = lastfm._client.get.call_args
        sent = kwargs["params"]
        assert sent["api_key"] == "test_api_key"
        assert sent["method"] == "user.getInfo"
        assert sent["format"] == "json"
        assert sent["user"] == "bob"

    def test_signed_adds_sk_and_api_sig(self, lastfm):
        lastfm._client.post.return_value = _http_ok({})
        lastfm._call("track.love", {"artist": "x", "track": "y"}, signed=True, post=True)
        _, kwargs = lastfm._client.post.call_args
        sent = kwargs["data"]
        assert sent["sk"] == "test_sk"
        assert "api_sig" in sent
        assert len(sent["api_sig"]) == 32

    def test_signed_raises_without_session_key(self, lastfm, monkeypatch):
        monkeypatch.setattr(sync, "LASTFM_SESSION_KEY", "")
        with pytest.raises(RuntimeError, match="LASTFM_SESSION_KEY"):
            lastfm._call("track.love", {}, signed=True, post=True)

    def test_raises_on_api_error(self, lastfm):
        lastfm._client.get.return_value = _http_ok({"error": 4, "message": "Auth failed"})
        with pytest.raises(RuntimeError, match="Auth failed"):
            lastfm._call("some.method", {})

    def test_raises_on_http_error(self, lastfm):
        from httpx import HTTPStatusError, Request, Response

        resp = MagicMock(spec=Response)
        resp.raise_for_status.side_effect = HTTPStatusError("404", request=MagicMock(spec=Request), response=resp)
        lastfm._client.get.return_value = resp
        with pytest.raises(HTTPStatusError):
            lastfm._call("some.method", {})


@pytest.mark.unit
class TestLastFmGetLovedTracks:
    def test_single_page(self, lastfm, lfm_page):
        lastfm._client.get.return_value = _http_ok(lfm_page([("Radiohead", "True Love Waits"), ("Björk", "Jóga")]))
        result = lastfm.get_loved_tracks()
        assert ("radiohead", "true love waits") in result
        assert ("björk", "jóga") in result

    def test_empty_response(self, lastfm, lfm_page):
        lastfm._client.get.return_value = _http_ok(lfm_page([]))
        assert lastfm.get_loved_tracks() == set()

    def test_paginates_multiple_pages(self, lastfm, lfm_page):
        lastfm._client.get.side_effect = [
            _http_ok(lfm_page([("Artist A", "Track A")], page=1, total_pages=2)),
            _http_ok(lfm_page([("Artist B", "Track B")], page=2, total_pages=2)),
        ]
        result = lastfm.get_loved_tracks()
        assert ("artist a", "track a") in result
        assert ("artist b", "track b") in result

    def test_skips_entries_missing_artist_or_title(self, lastfm):
        data = {
            "lovedtracks": {
                "track": [
                    {"name": "", "artist": {"name": "Radiohead"}},
                    {"name": "True Love Waits", "artist": {"name": ""}},
                    {"name": "Joga", "artist": {"name": "Bjork"}},
                ],
                "@attr": {"totalPages": "1"},
            }
        }
        lastfm._client.get.return_value = _http_ok(data)
        result = lastfm.get_loved_tracks()
        assert result == {("bjork", "joga")}

    def test_raises_without_username(self, lastfm, monkeypatch):
        monkeypatch.setattr(sync, "LASTFM_USERNAME", "")
        with pytest.raises(RuntimeError, match="LASTFM_USERNAME"):
            lastfm.get_loved_tracks()


@pytest.mark.unit
class TestLastFmLoveUnlove:
    def test_love_calls_correct_method(self, lastfm):
        lastfm._client.post.return_value = _http_ok({})
        lastfm.love("Radiohead", "True Love Waits")
        _, kwargs = lastfm._client.post.call_args
        assert kwargs["data"]["method"] == "track.love"
        assert kwargs["data"]["artist"] == "Radiohead"
        assert kwargs["data"]["track"] == "True Love Waits"

    def test_unlove_calls_correct_method(self, lastfm):
        lastfm._client.post.return_value = _http_ok({})
        lastfm.unlove("Radiohead", "True Love Waits")
        _, kwargs = lastfm._client.post.call_args
        assert kwargs["data"]["method"] == "track.unlove"


@pytest.mark.unit
class TestPlexGetLovedTracks:
    def test_includes_track_at_threshold(self, plex_client, plex_section, mock_track):
        plex_section.searchTracks.return_value = [mock_track("Radiohead", "True Love Waits", rating=8.0)]
        assert ("radiohead", "true love waits") in plex_client.get_loved_tracks()

    def test_includes_track_above_threshold(self, plex_client, plex_section, mock_track):
        plex_section.searchTracks.return_value = [mock_track("Radiohead", "True Love Waits", rating=10.0)]
        assert ("radiohead", "true love waits") in plex_client.get_loved_tracks()

    def test_excludes_track_below_threshold(self, plex_client, plex_section, mock_track):
        plex_section.searchTracks.return_value = [mock_track("Radiohead", "True Love Waits", rating=5.0)]
        assert plex_client.get_loved_tracks() == set()

    def test_excludes_unrated_track(self, plex_client, plex_section, mock_track):
        plex_section.searchTracks.return_value = [mock_track("Radiohead", "True Love Waits", rating=None)]
        assert plex_client.get_loved_tracks() == set()

    def test_populates_track_map_for_later_find(self, plex_client, plex_section, mock_track):
        t = mock_track("Radiohead", "True Love Waits", rating=10.0)
        plex_section.searchTracks.return_value = [t]
        plex_client.get_loved_tracks()
        assert plex_client.find("Radiohead", "True Love Waits") is t


@pytest.mark.unit
class TestPlexFind:
    def test_returns_from_cache_without_searching(self, plex_client, plex_section, mock_track):
        t = mock_track("Radiohead", "True Love Waits")
        plex_client._track_map[("radiohead", "true love waits")] = t
        assert plex_client.find("Radiohead", "True Love Waits") is t
        plex_section.searchTracks.assert_not_called()

    def test_searches_and_normalises_for_match(self, plex_client, plex_section, mock_track):
        t = mock_track("Radiohead", "True Love Waits")
        plex_section.searchTracks.return_value = [t]
        assert plex_client.find("RADIOHEAD", "TRUE LOVE WAITS") is t

    def test_returns_none_when_not_found(self, plex_client, plex_section):
        plex_section.searchTracks.return_value = []
        assert plex_client.find("Unknown", "Ghost") is None

    def test_ignores_title_match_with_wrong_artist(self, plex_client, plex_section, mock_track):
        t = mock_track("Other Artist", "True Love Waits")
        plex_section.searchTracks.return_value = [t]
        assert plex_client.find("Radiohead", "True Love Waits") is None


@pytest.mark.unit
class TestPlexSetLoved:
    def test_love_rates_with_loved_rating(self, plex_client, mock_track):
        t = mock_track("x", "y")
        plex_client.set_loved(t, True)
        t.rate.assert_called_once_with(10.0)

    def test_unlove_rates_with_zero(self, plex_client, mock_track):
        t = mock_track("x", "y")
        plex_client.set_loved(t, False)
        t.rate.assert_called_once_with(0.0)
