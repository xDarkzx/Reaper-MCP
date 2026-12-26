"""Where the IPC directory lives, and the error when the two ends disagree.

Issue #57: on macOS, REAPER (started by launchd) has TMPDIR=/var/folders/.../T/
and the Lua bridge builds its IPC directory there. A server started by an MCP
client can have no TMPDIR, so ``tempfile.gettempdir()`` gave ``/tmp`` and the
two sides never saw each other's files. These tests pin the resolution rules
and the diagnostic that names the folder the heartbeat was found in.

Pure logic, no REAPER. The macOS rules are exercised on any platform by
passing the platform, environment and ``confstr`` in.
"""

import os
import sys
import tempfile
import time

import pytest

from reaper_mcp.reaper_client import (
    ReaperClient,
    _find_foreign_lock,
    _lock_mismatch_message,
)
from reaper_mcp_shared.constants import (
    Connection,
    darwin_user_temp_dir,
    resolve_temp_dir,
)
from reaper_mcp_shared.error_codes import ErrorCode, ReaperMCPError


def _confstr_returning(value):
    def confstr(name):
        assert name == "CS_DARWIN_USER_TEMP_DIR"
        return value
    return confstr


def _confstr_raising(exc):
    def confstr(name):
        raise exc
    return confstr


def _make_lock(parent, age_seconds=0.0):
    """Create ``<parent>/reaper_mcp/server.lock`` last refreshed ``age_seconds`` ago."""
    folder = parent / "reaper_mcp"
    folder.mkdir(parents=True)
    lock = folder / "server.lock"
    lock.write_text("1")
    stamp = time.time() - age_seconds
    os.utime(lock, (stamp, stamp))
    return str(lock)


class TestResolveTempDir:
    def test_other_platforms_keep_using_tempfile(self, tmp_path):
        env = {"TMPDIR": str(tmp_path)}
        for platform in ("win32", "linux"):
            assert resolve_temp_dir(platform, env, _confstr_returning(str(tmp_path))) \
                == tempfile.gettempdir()

    def test_macos_uses_tmpdir_when_it_is_usable(self, tmp_path):
        env = {"TMPDIR": str(tmp_path)}
        assert resolve_temp_dir("darwin", env, _confstr_returning("/elsewhere/")) \
            == str(tmp_path)

    def test_macos_without_tmpdir_uses_the_per_user_temp_dir(self, tmp_path):
        # The issue #57 case: no TMPDIR in the server's environment.
        user_dir = tmp_path / "T"
        user_dir.mkdir()
        assert resolve_temp_dir("darwin", {}, _confstr_returning(str(user_dir) + "/")) \
            == str(user_dir)

    def test_macos_empty_tmpdir_counts_as_unset(self, tmp_path):
        assert resolve_temp_dir("darwin", {"TMPDIR": ""}, _confstr_returning(str(tmp_path))) \
            == str(tmp_path)

    def test_macos_unusable_tmpdir_falls_through_to_the_per_user_temp_dir(self, tmp_path):
        missing = tmp_path / "does-not-exist"
        user_dir = tmp_path / "T"
        user_dir.mkdir()
        env = {"TMPDIR": str(missing)}
        assert resolve_temp_dir("darwin", env, _confstr_returning(str(user_dir))) \
            == str(user_dir)

    @pytest.mark.parametrize("failure", [ValueError("unknown name"), OSError("undefined")])
    def test_macos_falls_back_to_tempfile_when_confstr_fails(self, failure):
        assert resolve_temp_dir("darwin", {}, _confstr_raising(failure)) \
            == tempfile.gettempdir()

    def test_macos_falls_back_to_tempfile_when_the_per_user_dir_is_missing(self, tmp_path):
        gone = str(tmp_path / "gone")
        assert resolve_temp_dir("darwin", {}, _confstr_returning(gone)) \
            == tempfile.gettempdir()


class TestDarwinUserTempDir:
    def test_trailing_slash_is_stripped(self, tmp_path):
        assert darwin_user_temp_dir(_confstr_returning(str(tmp_path) + "/")) == str(tmp_path)

    @pytest.mark.parametrize("value", ["", None, "/", "relative-but-missing"])
    def test_unusable_values_give_none(self, value):
        assert darwin_user_temp_dir(_confstr_returning(value)) is None

    def test_real_confstr_never_raises_on_this_platform(self):
        # On macOS this is the real per-user dir; elsewhere the name is
        # unknown and the answer must be None, not an exception.
        result = darwin_user_temp_dir()
        assert result is None or os.path.isdir(result)


class TestFindForeignLock:
    MAX_AGE = 60

    def test_finds_a_fresh_heartbeat_in_another_folder(self, tmp_path):
        mine = tmp_path / "mine"
        other = tmp_path / "other"
        mine.mkdir()
        lock = _make_lock(other, age_seconds=3)
        found = _find_foreign_lock(str(mine / "reaper_mcp"), [str(other)], self.MAX_AGE)
        assert found is not None
        assert found[0] == lock
        assert 2 <= found[1] < 30

    def test_ignores_the_folder_this_server_already_uses(self, tmp_path):
        _make_lock(tmp_path)
        assert _find_foreign_lock(str(tmp_path / "reaper_mcp"), [str(tmp_path)], self.MAX_AGE) is None

    def test_ignores_a_stale_heartbeat(self, tmp_path):
        _make_lock(tmp_path / "other", age_seconds=500)
        assert _find_foreign_lock(str(tmp_path / "mine" / "reaper_mcp"),
                                  [str(tmp_path / "other")], self.MAX_AGE) is None

    def test_prefers_the_most_recently_refreshed(self, tmp_path):
        _make_lock(tmp_path / "older", age_seconds=40)
        newer = _make_lock(tmp_path / "newer", age_seconds=5)
        found = _find_foreign_lock(str(tmp_path / "mine" / "reaper_mcp"),
                                   [str(tmp_path / "older"), str(tmp_path / "newer")],
                                   self.MAX_AGE)
        assert found is not None and found[0] == newer

    def test_blank_missing_and_repeated_parents_are_harmless(self, tmp_path):
        other = tmp_path / "other"
        lock = _make_lock(other, age_seconds=1)
        found = _find_foreign_lock(
            str(tmp_path / "mine" / "reaper_mcp"),
            ["", str(tmp_path / "nowhere"), str(other), str(other)],
            self.MAX_AGE,
        )
        assert found is not None and found[0] == lock

    def test_nothing_found_is_none(self, tmp_path):
        assert _find_foreign_lock(str(tmp_path / "reaper_mcp"), [], self.MAX_AGE) is None


class TestLockMismatchMessage:
    def test_names_both_files_and_the_fix(self, tmp_path, monkeypatch):
        monkeypatch.setattr(Connection, "LOCK_FILE", str(tmp_path / "mine" / "server.lock"))
        lock = str(tmp_path / "theirs" / "reaper_mcp" / "server.lock")
        message = _lock_mismatch_message(lock, 4.2)
        variable = "TEMP" if sys.platform == "win32" else "TMPDIR"
        assert str(tmp_path / "mine" / "server.lock") in message
        assert lock in message
        assert f"{variable}={tmp_path / 'theirs'}" in message
        assert "4s ago" in message


class TestCheckServerMissingLock:
    @pytest.fixture
    def client(self, tmp_path, monkeypatch):
        mine = tmp_path / "mine" / "reaper_mcp"
        mine.mkdir(parents=True)
        monkeypatch.setattr(Connection, "IPC_DIR", str(mine))
        monkeypatch.setattr(Connection, "LOCK_FILE", str(mine / "server.lock"))
        monkeypatch.setattr("reaper_mcp.reaper_client._is_wsl", lambda: False)
        return ReaperClient.__new__(ReaperClient)

    def test_explains_a_heartbeat_found_in_another_folder(self, client, tmp_path, monkeypatch):
        other = tmp_path / "other"
        lock = _make_lock(other, age_seconds=2)
        monkeypatch.setattr("reaper_mcp.reaper_client._candidate_temp_parents",
                            lambda: [str(other)])
        with pytest.raises(ReaperMCPError) as caught:
            client._check_server()
        assert caught.value.code == ErrorCode.CONNECTION_REFUSED
        assert lock in caught.value.message
        assert "environment variable" in caught.value.message

    def test_without_a_heartbeat_anywhere_it_keeps_the_original_advice(self, client, tmp_path, monkeypatch):
        monkeypatch.setattr("reaper_mcp.reaper_client._candidate_temp_parents",
                            lambda: [str(tmp_path / "other")])
        with pytest.raises(ReaperMCPError) as caught:
            client._check_server()
        assert caught.value.code == ErrorCode.CONNECTION_REFUSED
        assert "Load ReaScript" in caught.value.message
        assert Connection.LOCK_FILE in caught.value.message
        assert "environment variable" not in caught.value.message

    def test_a_present_lock_is_not_an_error(self, client, monkeypatch):
        with open(Connection.LOCK_FILE, "w") as f:
            f.write("1")
        client._check_server()
