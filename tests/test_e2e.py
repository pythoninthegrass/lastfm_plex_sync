# pyright: reportMissingImports=false
"""End-to-end tests: drive the full CLI through main() with all external deps mocked."""

import pytest
import sync
import sys


def run_cli(monkeypatch, *cli_args):
    """Patch sys.argv and invoke sync.main() — the same entry point as ./sync.py."""
    monkeypatch.setattr(sys, "argv", ["sync.py", *cli_args])
    sync.main()


@pytest.mark.e2e
class TestSyncApplyCLI:
    """Full apply run — covers all five merge branches in one shot."""

    # Keys arranged to hit every branch of merge()
    P1 = ("radiohead", "true love waits")  # in lfm, not plex, not snapshot → add_plex
    P2 = ("bjork", "joga")  # not lfm, in plex, not snapshot  → add_lfm
    P3 = ("arcade fire", "tunnels")  # not lfm, in plex, in snapshot   → remove_plex
    P4 = ("pixies", "here comes your man")  # in lfm, not plex, in snapshot   → re_love_plex
    P5 = ("the national", "bloodbuzz ohio")  # in all three                    → no_change
    P6 = ("yo la tengo", "nuclear war")  # in all three                    → no_change

    def test_all_branches_apply(self, sync_mocks, monkeypatch, capsys):
        monkeypatch.setattr(sync, "LASTFM_SESSION_KEY", "sk")
        mock_lfm, mock_plex = sync_mocks

        mock_lfm.get_loved_tracks.return_value = {self.P1, self.P4, self.P5, self.P6}
        mock_plex.get_loved_tracks.return_value = {self.P2, self.P3, self.P5, self.P6}
        sync._save_state({self.P3, self.P4, self.P5, self.P6})
        sync.LASTFM_CACHE_FILE.write_text('{"timestamp": 1, "tracks": []}')

        run_cli(monkeypatch, "sync", "--apply")

        # Plex writes: add_plex(P1) + re_love_plex(P4) → True ×2; remove_plex(P3) → False ×1
        assert mock_plex.set_loved.call_count == 3
        true_calls = [c for c in mock_plex.set_loved.call_args_list if c.args[1] is True]
        false_calls = [c for c in mock_plex.set_loved.call_args_list if c.args[1] is False]
        assert len(true_calls) == 2
        assert len(false_calls) == 1

        # LFM write: add_lfm(P2)
        mock_lfm.love.assert_called_once_with(*self.P2)

        # Snapshot: lfm_loved | lfm_added = {P1,P4,P5,P6} | {P2}; P3 dropped (LFM authoritative)
        assert sync._load_state() == {self.P1, self.P2, self.P4, self.P5, self.P6}

        # Cache side-effects on apply
        assert not sync.LASTFM_CACHE_FILE.exists()
        assert sync.PLEX_CACHE_FILE.exists()

        # Console summary
        out = capsys.readouterr().out
        assert "4 change(s)" in out
        assert "2 unchanged" in out
        assert "Snapshot updated" in out

        # Log file sections always written
        log = sync.LOG_FILE.read_text()
        assert "direction=both  apply=True" in log
        assert "--- Sync actions ---" in log
        assert "--- Summary ---" in log
        assert "--- Plex loved tracks (" in log


@pytest.mark.e2e
class TestSyncDirectionCLI:
    """Direction flag filters which side receives writes."""

    P1 = ("radiohead", "true love waits")  # add_plex (plex-side action)
    P2 = ("bjork", "joga")  # add_lfm (lfm-side action)

    def test_to_plex_skips_lfm_writes(self, sync_mocks, monkeypatch):
        monkeypatch.setattr(sync, "LASTFM_SESSION_KEY", "sk")
        mock_lfm, mock_plex = sync_mocks
        mock_lfm.get_loved_tracks.return_value = {self.P1}
        mock_plex.get_loved_tracks.return_value = {self.P2}

        run_cli(monkeypatch, "sync", "--apply", "--direction=to-plex")

        mock_lfm.love.assert_not_called()
        mock_plex.set_loved.assert_called_once()  # P1 add_plex still executes

    def test_to_lastfm_skips_plex_writes(self, sync_mocks, monkeypatch):
        monkeypatch.setattr(sync, "LASTFM_SESSION_KEY", "sk")
        mock_lfm, mock_plex = sync_mocks
        mock_lfm.get_loved_tracks.return_value = {self.P1}
        mock_plex.get_loved_tracks.return_value = {self.P2}

        run_cli(monkeypatch, "sync", "--apply", "--direction=to-lastfm")

        mock_plex.set_loved.assert_not_called()
        mock_lfm.love.assert_called_once_with(*self.P2)  # P2 add_lfm executes


@pytest.mark.e2e
class TestSyncDryRunCLI:
    """Without --apply, nothing is written to disk or external services."""

    P1 = ("radiohead", "true love waits")  # would be add_plex
    P2 = ("bjork", "joga")  # would be add_lfm

    def test_no_writes(self, sync_mocks, monkeypatch):
        mock_lfm, mock_plex = sync_mocks
        mock_lfm.get_loved_tracks.return_value = {self.P1}
        mock_plex.get_loved_tracks.return_value = {self.P2}

        run_cli(monkeypatch, "sync")

        mock_plex.set_loved.assert_not_called()
        mock_lfm.love.assert_not_called()
        assert not sync.STATE_FILE.exists()

    def test_dry_run_output(self, sync_mocks, monkeypatch, capsys):
        mock_lfm, mock_plex = sync_mocks
        mock_lfm.get_loved_tracks.return_value = {self.P1}
        mock_plex.get_loved_tracks.return_value = {self.P2}

        run_cli(monkeypatch, "sync")

        out = capsys.readouterr().out
        assert "Dry run" in out
        assert "2 change(s)" in out

    def test_log_written_on_dry_run(self, sync_mocks, monkeypatch):
        mock_lfm, _ = sync_mocks
        mock_lfm.get_loved_tracks.return_value = {self.P1}

        run_cli(monkeypatch, "sync")

        log = sync.LOG_FILE.read_text()
        assert "direction=both  apply=False" in log
        assert "radiohead" in log


@pytest.mark.e2e
class TestSyncIdempotentCLI:
    """A second apply run on already-synced data produces no writes."""

    P1 = ("radiohead", "true love waits")
    P2 = ("bjork", "joga")

    def test_second_run_is_no_op(self, sync_mocks, monkeypatch, capsys):
        mock_lfm, mock_plex = sync_mocks
        loved = {self.P1, self.P2}
        mock_lfm.get_loved_tracks.return_value = loved
        mock_plex.get_loved_tracks.return_value = loved

        # First run: all no_change (lfm == plex), snapshot written as {P1, P2}
        run_cli(monkeypatch, "sync", "--apply")
        mock_plex.set_loved.reset_mock()
        mock_lfm.love.reset_mock()
        capsys.readouterr()  # discard first run's output

        # Second run: snapshot matches lfm+plex exactly → still all no_change
        run_cli(monkeypatch, "sync", "--apply")

        mock_plex.set_loved.assert_not_called()
        mock_lfm.love.assert_not_called()

        out = capsys.readouterr().out
        assert "0 change(s)" in out
        assert "2 unchanged" in out


@pytest.mark.e2e
class TestSyncEdgeCasesCLI:
    """Edge cases and error paths through the CLI boundary."""

    P1 = ("radiohead", "true love waits")  # add_plex trigger
    P2 = ("bjork", "joga")  # add_lfm trigger

    def test_unmatched_plex_track_logs_warning(self, sync_mocks, monkeypatch):
        mock_lfm, mock_plex = sync_mocks
        mock_lfm.get_loved_tracks.return_value = {self.P1}
        mock_plex.find.return_value = None  # track absent from Plex library

        run_cli(monkeypatch, "sync", "--apply")

        mock_plex.set_loved.assert_not_called()
        log = sync.LOG_FILE.read_text()
        assert "WARNING" in log
        assert "not found in Plex" in log

    def test_missing_session_key_warns_and_skips_lfm_write(self, sync_mocks, monkeypatch):
        monkeypatch.setattr(sync, "LASTFM_SESSION_KEY", "")
        mock_lfm, mock_plex = sync_mocks
        mock_plex.get_loved_tracks.return_value = {self.P2}

        run_cli(monkeypatch, "sync", "--apply")

        mock_lfm.love.assert_not_called()
        assert "LASTFM_SESSION_KEY" in sync.LOG_FILE.read_text()

    def test_runtime_error_exits_with_code_1(self, sync_mocks, monkeypatch, capsys):
        mock_lfm, mock_plex = sync_mocks
        mock_plex.get_loved_tracks.side_effect = RuntimeError("boom")

        with pytest.raises(SystemExit) as exc_info:
            run_cli(monkeypatch, "sync", "--apply")

        assert exc_info.value.code == 1
        assert "ERROR: boom" in capsys.readouterr().out

    def test_missing_subcommand_exits_with_code_2(self, sync_mocks, monkeypatch):
        with pytest.raises(SystemExit) as exc_info:
            run_cli(monkeypatch)  # no subcommand → argparse exits 2

        assert exc_info.value.code == 2
