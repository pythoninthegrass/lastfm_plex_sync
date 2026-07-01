"""Integration tests for command flows — all external deps are mocked."""

import argparse
import pytest
import sync
from tests.common import sync_args
from unittest.mock import MagicMock, patch


@pytest.mark.integration
class TestCmdSyncDryRun:
    def test_no_writes_occur(self, sync_mocks, capsys):
        mock_lfm, mock_plex = sync_mocks
        mock_lfm.get_loved_tracks.return_value = {("radiohead", "true love waits")}

        sync.cmd_sync(sync_args())

        mock_lfm.love.assert_not_called()
        mock_lfm.unlove.assert_not_called()
        mock_plex.set_loved.assert_not_called()

    def test_snapshot_not_written(self, sync_mocks, tmp_state):
        state_file, _ = tmp_state
        mock_lfm, _ = sync_mocks
        mock_lfm.get_loved_tracks.return_value = {("radiohead", "true love waits")}

        sync.cmd_sync(sync_args())

        assert not state_file.exists()

    def test_reports_pending_actions(self, sync_mocks):
        mock_lfm, mock_plex = sync_mocks
        mock_lfm.get_loved_tracks.return_value = {("radiohead", "true love waits")}
        mock_plex.get_loved_tracks.return_value = {("bjork", "joga")}

        sync.cmd_sync(sync_args())

        log_text = sync.LOG_FILE.read_text()
        assert "radiohead" in log_text
        assert "bjork" in log_text


@pytest.mark.integration
class TestCmdSyncApplyBoth:
    def _args(self, **kwargs):
        return sync_args(apply=True, **kwargs)

    def test_new_lfm_track_loved_on_plex(self, sync_mocks, mock_track):
        mock_lfm, mock_plex = sync_mocks
        t = mock_track("Radiohead", "Creep")
        mock_lfm.get_loved_tracks.return_value = {("radiohead", "true love waits")}
        mock_plex.find.return_value = t

        sync.cmd_sync(self._args())

        mock_plex.set_loved.assert_called_once_with(t, True)
        mock_lfm.love.assert_not_called()

    def test_new_plex_track_loved_on_lfm(self, sync_mocks, monkeypatch):
        monkeypatch.setattr(sync, "LASTFM_SESSION_KEY", "sk")
        mock_lfm, mock_plex = sync_mocks
        mock_plex.get_loved_tracks.return_value = {("bjork", "joga")}

        sync.cmd_sync(self._args())

        mock_lfm.love.assert_called_once_with("bjork", "joga")
        mock_plex.set_loved.assert_not_called()

    def test_lfm_removal_unloves_plex(self, sync_mocks, mock_track):
        mock_lfm, mock_plex = sync_mocks
        key = ("radiohead", "true love waits")
        sync._save_state({key})
        mock_lfm.get_loved_tracks.return_value = set()
        mock_plex.get_loved_tracks.return_value = {key}
        t = mock_track("Radiohead", "Creep")
        mock_plex.find.return_value = t

        sync.cmd_sync(self._args())

        mock_plex.set_loved.assert_called_once_with(t, False)
        mock_lfm.unlove.assert_not_called()

    def test_conflict_lfm_wins_re_loves_plex(self, sync_mocks, mock_track):
        mock_lfm, mock_plex = sync_mocks
        key = ("radiohead", "true love waits")
        sync._save_state({key})
        mock_lfm.get_loved_tracks.return_value = {key}
        mock_plex.get_loved_tracks.return_value = set()
        t = mock_track("Radiohead", "Creep")
        mock_plex.find.return_value = t

        sync.cmd_sync(self._args())

        mock_plex.set_loved.assert_called_once_with(t, True)
        mock_lfm.love.assert_not_called()
        mock_lfm.unlove.assert_not_called()

    def test_snapshot_updated_to_lfm_state(self, sync_mocks, monkeypatch):
        monkeypatch.setattr(sync, "LASTFM_SESSION_KEY", "sk")
        mock_lfm, mock_plex = sync_mocks
        loved = {("radiohead", "true love waits"), ("bjork", "joga")}
        mock_lfm.get_loved_tracks.return_value = loved
        mock_plex.get_loved_tracks.return_value = loved

        sync.cmd_sync(self._args())

        state = sync._load_state()
        assert ("radiohead", "true love waits") in state
        assert ("bjork", "joga") in state

    def test_idempotent_second_run(self, sync_mocks):
        mock_lfm, mock_plex = sync_mocks
        loved = {("radiohead", "true love waits")}
        mock_lfm.get_loved_tracks.return_value = loved
        mock_plex.get_loved_tracks.return_value = loved

        sync.cmd_sync(self._args())
        mock_plex.set_loved.reset_mock()
        mock_lfm.love.reset_mock()

        sync.cmd_sync(self._args())

        mock_plex.set_loved.assert_not_called()
        mock_lfm.love.assert_not_called()


@pytest.mark.integration
class TestCmdSyncDirection:
    def test_to_plex_skips_lfm_writes(self, sync_mocks, monkeypatch):
        monkeypatch.setattr(sync, "LASTFM_SESSION_KEY", "sk")
        mock_lfm, mock_plex = sync_mocks
        mock_plex.get_loved_tracks.return_value = {("bjork", "joga")}

        sync.cmd_sync(sync_args(apply=True, direction="to-plex"))

        mock_lfm.love.assert_not_called()

    def test_to_lastfm_skips_plex_writes(self, sync_mocks, monkeypatch):
        monkeypatch.setattr(sync, "LASTFM_SESSION_KEY", "sk")
        mock_lfm, mock_plex = sync_mocks
        mock_lfm.get_loved_tracks.return_value = {("radiohead", "true love waits")}

        sync.cmd_sync(sync_args(apply=True, direction="to-lastfm"))

        mock_plex.set_loved.assert_not_called()


@pytest.mark.integration
class TestCmdSyncEdgeCases:
    def test_unmatched_plex_track_logs_warning(self, sync_mocks):
        mock_lfm, mock_plex = sync_mocks
        mock_lfm.get_loved_tracks.return_value = {("unknown", "ghost")}
        mock_plex.find.return_value = None

        sync.cmd_sync(sync_args(apply=True))

        assert "WARNING" in sync.LOG_FILE.read_text()
        mock_plex.set_loved.assert_not_called()

    def test_add_lfm_warns_without_session_key(self, sync_mocks, monkeypatch):
        monkeypatch.setattr(sync, "LASTFM_SESSION_KEY", "")
        mock_lfm, mock_plex = sync_mocks
        mock_plex.get_loved_tracks.return_value = {("bjork", "joga")}

        sync.cmd_sync(sync_args(apply=True))

        assert "LASTFM_SESSION_KEY" in sync.LOG_FILE.read_text()
        mock_lfm.love.assert_not_called()

    def test_lfm_removal_skipped_when_track_absent_from_plex(self, sync_mocks):
        mock_lfm, mock_plex = sync_mocks
        key = ("radiohead", "true love waits")
        sync._save_state({key})
        mock_lfm.get_loved_tracks.return_value = set()
        mock_plex.get_loved_tracks.return_value = {key}
        mock_plex.find.return_value = None  # not found

        sync.cmd_sync(sync_args(apply=True))

        mock_plex.set_loved.assert_not_called()


@pytest.mark.integration
class TestCmdLogin:
    def _args(self, force: bool = False) -> argparse.Namespace:
        return argparse.Namespace(force=force)

    def test_uses_cached_token_when_valid(self, tmp_state, capsys):
        _, token_path = tmp_state
        token_path.write_text("cached_token")

        mock_account = MagicMock()
        mock_account.username = "testuser"

        with patch("plexapi.myplex.MyPlexAccount", return_value=mock_account):
            sync.cmd_login(self._args())

        assert "testuser" in capsys.readouterr().out

    def test_force_re_authenticates_even_with_cached_token(self, tmp_state):
        _, token_path = tmp_state
        token_path.write_text("old_token")

        mock_pin = MagicMock()
        mock_pin.waitForLogin.return_value = True
        mock_pin.token = "new_token"
        mock_pin.oauthUrl.return_value = "https://app.plex.tv/auth"

        mock_account = MagicMock()
        mock_account.username = "testuser"

        with (
            patch("plexapi.myplex.MyPlexPinLogin", return_value=mock_pin),
            patch("plexapi.myplex.MyPlexAccount", return_value=mock_account),
        ):
            sync.cmd_login(self._args(force=True))

        assert sync._load_plex_token() == "new_token"

    def test_login_timeout_exits_with_error(self, tmp_state):
        mock_pin = MagicMock()
        mock_pin.waitForLogin.return_value = False
        mock_pin.oauthUrl.return_value = "https://app.plex.tv/auth"

        with patch("plexapi.myplex.MyPlexPinLogin", return_value=mock_pin), pytest.raises(SystemExit):
            sync.cmd_login(self._args(force=True))

    def test_invalid_cached_token_triggers_reauth(self, tmp_state, capsys):
        _, token_path = tmp_state
        token_path.write_text("bad_token")

        mock_account = MagicMock()
        mock_account.side_effect = Exception("Unauthorized")

        mock_pin = MagicMock()
        mock_pin.waitForLogin.return_value = True
        mock_pin.token = "fresh_token"
        mock_pin.oauthUrl.return_value = "https://app.plex.tv/auth"

        good_account = MagicMock()
        good_account.username = "testuser"

        with (
            patch("plexapi.myplex.MyPlexAccount", side_effect=[Exception("bad"), good_account]),
            patch("plexapi.myplex.MyPlexPinLogin", return_value=mock_pin),
        ):
            sync.cmd_login(self._args())

        assert sync._load_plex_token() == "fresh_token"
