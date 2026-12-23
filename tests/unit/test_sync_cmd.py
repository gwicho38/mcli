"""Unit tests for sync command functionality.

Tests IPFS sync, lockfile management, and related utilities.
"""

import json
import os
import shutil
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from click.testing import CliRunner

from mcli.app.sync_cmd import _ipfs_daemon_running, _ipfs_initialized, _ipfs_installed, sync_group


class TestIPFSHelpers:
    """Tests for IPFS helper functions."""

    def test_ipfs_installed_when_available(self):
        """Test _ipfs_installed returns True when ipfs is in PATH."""
        with patch("shutil.which", return_value="/usr/local/bin/ipfs"):
            assert _ipfs_installed() is True

    def test_ipfs_installed_when_not_available(self):
        """Test _ipfs_installed returns False when ipfs is not in PATH."""
        with patch("shutil.which", return_value=None):
            assert _ipfs_installed() is False

    def test_ipfs_initialized_when_config_exists(self, tmp_path):
        """Test _ipfs_initialized returns True when .ipfs/config exists."""
        with patch.object(Path, "home", return_value=tmp_path):
            ipfs_dir = tmp_path / ".ipfs"
            ipfs_dir.mkdir()
            (ipfs_dir / "config").write_text("{}")

            assert _ipfs_initialized() is True

    def test_ipfs_initialized_when_not_initialized(self, tmp_path):
        """Test _ipfs_initialized returns False when .ipfs doesn't exist."""
        with patch.object(Path, "home", return_value=tmp_path):
            assert _ipfs_initialized() is False

    def test_ipfs_initialized_when_config_missing(self, tmp_path):
        """Test _ipfs_initialized returns False when config file missing."""
        with patch.object(Path, "home", return_value=tmp_path):
            ipfs_dir = tmp_path / ".ipfs"
            ipfs_dir.mkdir()
            # No config file

            assert _ipfs_initialized() is False

    def test_ipfs_daemon_running_when_running(self):
        """Test _ipfs_daemon_running returns True when daemon responds."""
        with patch("requests.post") as mock_post:
            mock_post.return_value = MagicMock(status_code=200)
            assert _ipfs_daemon_running() is True

    def test_ipfs_daemon_running_when_not_running(self):
        """Test _ipfs_daemon_running returns False on connection error."""
        with patch("requests.post") as mock_post:
            mock_post.side_effect = ConnectionError("Connection refused")
            assert _ipfs_daemon_running() is False

    def test_ipfs_daemon_running_on_timeout(self):
        """Test _ipfs_daemon_running returns False on timeout."""
        import requests

        with patch("requests.post") as mock_post:
            mock_post.side_effect = requests.exceptions.Timeout()
            assert _ipfs_daemon_running() is False


class TestSyncStatusCommand:
    """Tests for the sync status command."""

    def test_sync_status_no_scripts(self, tmp_path):
        """Test sync status with no workflow scripts."""
        runner = CliRunner()

        with patch("mcli.app.sync_cmd.get_custom_commands_dir", return_value=tmp_path):
            result = runner.invoke(sync_group, ["status"])

            assert result.exit_code == 0
            assert "No" in result.output and "workflow" in result.output.lower()

    def test_sync_status_with_scripts(self, tmp_path):
        """Test sync status with workflow scripts."""
        runner = CliRunner()

        # Create a test script
        workflows_dir = tmp_path / "workflows"
        workflows_dir.mkdir()
        test_script = workflows_dir / "test_cmd.py"
        test_script.write_text(
            """#!/usr/bin/env python3
# @description: Test command
# @version: 1.0.0
print("Hello")
"""
        )

        with patch("mcli.app.sync_cmd.get_custom_commands_dir", return_value=workflows_dir):
            result = runner.invoke(sync_group, ["status"])

            assert result.exit_code == 0


class TestSyncInitCommand:
    """Tests for the sync init command."""

    def test_sync_init_ipfs_not_installed(self):
        """Test sync init when IPFS is not installed."""
        runner = CliRunner()

        with patch("mcli.app.sync_cmd._ipfs_installed", return_value=False):
            result = runner.invoke(sync_group, ["init"])

            assert "not installed" in result.output.lower() or "IPFS" in result.output

    def test_sync_init_daemon_already_running(self):
        """Test sync init when daemon is already running."""
        runner = CliRunner()

        with (
            patch("mcli.app.sync_cmd._ipfs_installed", return_value=True),
            patch("mcli.app.sync_cmd._ipfs_initialized", return_value=True),
            patch("mcli.app.sync_cmd._ipfs_daemon_running", return_value=True),
        ):
            result = runner.invoke(sync_group, ["init"])

            assert result.exit_code == 0
            assert "already running" in result.output.lower()


class TestSyncUpdateCommand:
    """Tests for the sync update command."""

    def test_sync_update_creates_lockfile(self, tmp_path):
        """Test sync update creates lockfile from scripts."""
        runner = CliRunner()

        # Create a test script
        workflows_dir = tmp_path / "workflows"
        workflows_dir.mkdir()
        test_script = workflows_dir / "my_cmd.py"
        test_script.write_text(
            """#!/usr/bin/env python3
# @description: My test command
# @version: 2.0.0
print("Test")
"""
        )

        with patch("mcli.app.sync_cmd.get_custom_commands_dir", return_value=workflows_dir):
            result = runner.invoke(sync_group, ["update"])

            # Should succeed or indicate status
            # Note: Actual behavior depends on ScriptLoader implementation
            assert result.exit_code in [0, 1]  # May fail if no scripts match

    def test_second_sync_update_is_byte_identical_when_scripts_are_unchanged(self, tmp_path):
        """A no-op update must not churn lockfile bytes or generation metadata."""
        runner = CliRunner()
        workflows_dir = tmp_path / "workflows"
        workflows_dir.mkdir()
        (workflows_dir / "stable.py").write_text(
            "#!/usr/bin/env python3\n# @description: stable\nprint('stable')\n"
        )

        with patch("mcli.app.sync_cmd.get_custom_commands_dir", return_value=workflows_dir):
            first_result = runner.invoke(sync_group, ["update"])
            assert first_result.exit_code == 0, first_result.output
            lockfile_path = workflows_dir / "commands.lock.json"
            first_bytes = lockfile_path.read_bytes()

            second_result = runner.invoke(sync_group, ["update"])

        assert second_result.exit_code == 0, second_result.output
        assert lockfile_path.read_bytes() == first_bytes

    def test_changed_script_only_updates_its_entry_and_generation_metadata(self, tmp_path):
        """Filesystem timestamp drift must not modify an unchanged command entry."""
        runner = CliRunner()
        workflows_dir = tmp_path / "workflows"
        workflows_dir.mkdir()
        stable_script = workflows_dir / "stable.py"
        changed_script = workflows_dir / "changed.py"
        stable_script.write_text(
            "#!/usr/bin/env python3\n# @description: stable\nprint('stable')\n"
        )
        changed_script.write_text(
            "#!/usr/bin/env python3\n# @description: changed\nprint('before')\n"
        )

        with patch("mcli.app.sync_cmd.get_custom_commands_dir", return_value=workflows_dir):
            first_result = runner.invoke(sync_group, ["update"])
            assert first_result.exit_code == 0, first_result.output
            lockfile_path = workflows_dir / "commands.lock.json"
            before = json.loads(lockfile_path.read_text())

            stable_mtime = stable_script.stat().st_mtime + 60
            os.utime(stable_script, (stable_mtime, stable_mtime))
            changed_script.write_text(
                "#!/usr/bin/env python3\n# @description: changed\nprint('after')\n"
            )
            second_result = runner.invoke(sync_group, ["update"])

        assert second_result.exit_code == 0, second_result.output
        after = json.loads(lockfile_path.read_text())
        assert after["commands"]["stable"] == before["commands"]["stable"]
        assert after["commands"]["changed"] != before["commands"]["changed"]
        assert after["generated_at"] != before["generated_at"]
        assert set(after) == set(before)

    @pytest.mark.parametrize("invalid_commands", [[], "invalid", None])
    def test_sync_update_replaces_invalid_command_maps(self, tmp_path, invalid_commands):
        """Invalid v2 command maps must be regenerated instead of crashing."""
        runner = CliRunner()
        workflows_dir = tmp_path / "workflows"
        workflows_dir.mkdir()
        (workflows_dir / "stable.py").write_text(
            "#!/usr/bin/env python3\n# @description: stable\nprint('stable')\n"
        )
        lockfile_path = workflows_dir / "commands.lock.json"
        lockfile_path.write_text(
            json.dumps(
                {
                    "version": "2.0",
                    "generated_at": "2026-09-01T12:00:00Z",
                    "commands": invalid_commands,
                }
            )
        )

        with patch("mcli.app.sync_cmd.get_custom_commands_dir", return_value=workflows_dir):
            result = runner.invoke(sync_group, ["update"])

        assert result.exit_code == 0, result.output
        regenerated = json.loads(lockfile_path.read_text())
        assert regenerated["commands"]["stable"]["file"] == "stable.py"

    @pytest.mark.parametrize(
        "invalid_generated_at",
        [pytest.param("missing", id="missing"), None, "not-a-timestamp", 123],
    )
    def test_sync_update_replaces_invalid_generated_at(self, tmp_path, invalid_generated_at):
        """Generation metadata is reusable only when it is a valid UTC ISO string."""
        runner = CliRunner()
        workflows_dir = tmp_path / "workflows"
        workflows_dir.mkdir()
        (workflows_dir / "stable.py").write_text(
            "#!/usr/bin/env python3\n# @description: stable\nprint('stable')\n"
        )
        lockfile_path = workflows_dir / "commands.lock.json"

        with patch("mcli.app.sync_cmd.get_custom_commands_dir", return_value=workflows_dir):
            assert runner.invoke(sync_group, ["update"]).exit_code == 0
            lockfile = json.loads(lockfile_path.read_text())
            if invalid_generated_at == "missing":
                lockfile.pop("generated_at")
            else:
                lockfile["generated_at"] = invalid_generated_at
            lockfile_path.write_text(json.dumps(lockfile, indent=2))
            result = runner.invoke(sync_group, ["update"])

        assert result.exit_code == 0, result.output
        regenerated = json.loads(lockfile_path.read_text())
        assert isinstance(regenerated["generated_at"], str)
        assert regenerated["generated_at"].endswith("Z")
        assert regenerated["generated_at"] != invalid_generated_at

    def test_sync_update_regenerates_old_schema_version(self, tmp_path):
        """An old schema can't lend its generation timestamp to a v2 lockfile."""
        runner = CliRunner()
        workflows_dir = tmp_path / "workflows"
        workflows_dir.mkdir()
        (workflows_dir / "stable.py").write_text("print('stable')\n")
        lockfile_path = workflows_dir / "commands.lock.json"

        with patch("mcli.app.sync_cmd.get_custom_commands_dir", return_value=workflows_dir):
            assert runner.invoke(sync_group, ["update"]).exit_code == 0
            lockfile = json.loads(lockfile_path.read_text())
            old_timestamp = lockfile["generated_at"]
            lockfile["version"] = "1.0"
            lockfile_path.write_text(json.dumps(lockfile, indent=2))
            result = runner.invoke(sync_group, ["update"])

        assert result.exit_code == 0, result.output
        regenerated = json.loads(lockfile_path.read_text())
        assert regenerated["version"] == "2.0"
        assert regenerated["generated_at"] != old_timestamp

    def test_update_writes_lockfile_that_push_reads(self, tmp_path):
        """Regression: `sync update` must write the SAME lockfile `sync push` reads.

        Previously `update` wrote ``workflows.lock.json`` (via ScriptLoader)
        while `push`/`pull` read ``commands.lock.json``, so every push after an
        update failed with "Lockfile not found". The two commands MUST agree on
        the lockfile filename.
        """
        from mcli.lib.constants import FileNames

        runner = CliRunner()
        workflows_dir = tmp_path / "workflows"
        workflows_dir.mkdir()
        (workflows_dir / "my_cmd.py").write_text(
            "#!/usr/bin/env python3\n"
            "# @description: My test command\n"
            "# @version: 2.0.0\n"
            'print("Test")\n'
        )

        with patch("mcli.app.sync_cmd.get_custom_commands_dir", return_value=workflows_dir):
            result = runner.invoke(sync_group, ["update"])

        assert result.exit_code == 0, result.output
        # `sync push` reads exactly this path (see sync_cmd.sync_push); it MUST
        # exist after `update`, otherwise push reports LOCKFILE_NOT_FOUND.
        push_lockfile = workflows_dir / FileNames.COMMANDS_LOCK_JSON
        assert push_lockfile.exists(), (
            f"update did not create the lockfile push reads "
            f"({FileNames.COMMANDS_LOCK_JSON}); dir contains "
            f"{sorted(p.name for p in workflows_dir.iterdir())}"
        )

    def test_push_finds_lockfile_after_update(self, tmp_path):
        """Regression: `sync push` locates the lockfile produced by `sync update`.

        End-to-end wiring check (IPFS mocked): after `update`, `push` must NOT
        report LOCKFILE_NOT_FOUND and must hand the produced lockfile to
        ``IPFSSync.push``.
        """
        runner = CliRunner()
        workflows_dir = tmp_path / "workflows"
        workflows_dir.mkdir()
        (workflows_dir / "my_cmd.py").write_text(
            "#!/usr/bin/env python3\n# @description: c\n# @version: 1.0.0\nprint('x')\n"
        )

        with patch("mcli.app.sync_cmd.get_custom_commands_dir", return_value=workflows_dir):
            update_result = runner.invoke(sync_group, ["update"])
            assert update_result.exit_code == 0, update_result.output

            with (
                patch("mcli.lib.ipfs_utils.ensure_daemon_running", return_value=True),
                patch("mcli.lib.ipfs_sync.IPFSSync") as mock_sync_cls,
            ):
                mock_sync_cls.return_value.push.return_value = "QmFakeCid"
                result = runner.invoke(sync_group, ["push"])

        assert "not found" not in result.output.lower(), result.output
        mock_push = mock_sync_cls.return_value.push
        mock_push.assert_called_once()
        # push must receive the lockfile that `update` actually wrote.
        called_path = Path(mock_push.call_args.args[0])
        assert called_path.exists(), f"push received non-existent lockfile: {called_path}"


class TestSyncPushCommand:
    """Tests for the sync push command."""

    def test_sync_push_no_daemon(self, tmp_path):
        """Test sync push fails gracefully when daemon not running."""
        runner = CliRunner()
        workflows_dir = self._setup_pushable_repo(tmp_path)

        # Patch the name `push` really uses; otherwise this test starts a real daemon (#177).
        with (
            patch("mcli.app.sync_cmd.get_custom_commands_dir", return_value=workflows_dir),
            patch("mcli.lib.ipfs_utils.ensure_daemon_running", return_value=False) as ensure,
        ):
            result = runner.invoke(sync_group, ["push"])

            # Should indicate IPFS is not available
            assert result.exit_code in [0, 1]
        ensure.assert_called_once_with()

    def _setup_pushable_repo(self, tmp_path):
        """Create a workflows dir with a lockfile that `push` can read."""
        from click.testing import CliRunner

        runner = CliRunner()
        workflows_dir = tmp_path / "workflows"
        workflows_dir.mkdir()
        (workflows_dir / "c.py").write_text(
            "#!/usr/bin/env python3\n# @description: c\n# @version: 1.0.0\nprint('x')\n"
        )
        with patch("mcli.app.sync_cmd.get_custom_commands_dir", return_value=workflows_dir):
            assert runner.invoke(sync_group, ["update"]).exit_code == 0
        return workflows_dir

    def test_push_warns_when_ipns_publish_fails(self, tmp_path):
        """Regression: push must NOT claim teammates can pull when IPNS publish failed.

        Previously the IPNS hint was printed whenever a sync key was present,
        even if ``publish_to_ipns`` silently failed (e.g. daemon had no peers),
        giving a false impression that auto-resolve would work.
        """
        runner = CliRunner()
        workflows_dir = self._setup_pushable_repo(tmp_path)

        with (
            patch("mcli.app.sync_cmd.get_custom_commands_dir", return_value=workflows_dir),
            patch("mcli.lib.ipfs_utils.ensure_daemon_running", return_value=True),
            patch("mcli.lib.ipns_manager.get_sync_key", return_value="k" * 64),
            patch("mcli.lib.ipfs_sync.IPFSSync") as mock_cls,
        ):
            mock_cls.return_value.push.return_value = "QmCid"
            mock_cls.return_value.last_ipns_name = None  # publish failed
            result = runner.invoke(sync_group, ["push"])

        assert "teammates can pull latest" not in result.output.lower(), result.output
        assert "ipns publish failed" in result.output.lower(), result.output

    def test_push_reports_ipns_success_when_published(self, tmp_path):
        """When IPNS publish succeeds, push surfaces the teammate pull hint."""
        runner = CliRunner()
        workflows_dir = self._setup_pushable_repo(tmp_path)

        with (
            patch("mcli.app.sync_cmd.get_custom_commands_dir", return_value=workflows_dir),
            patch("mcli.lib.ipfs_utils.ensure_daemon_running", return_value=True),
            patch("mcli.lib.ipns_manager.get_sync_key", return_value="k" * 64),
            patch("mcli.lib.ipfs_sync.IPFSSync") as mock_cls,
        ):
            mock_cls.return_value.push.return_value = "QmCid"
            mock_cls.return_value.last_ipns_name = "k51qzi5fakeipnsname"
            result = runner.invoke(sync_group, ["push"])

        assert "teammates can pull latest" in result.output.lower(), result.output


class TestSyncPullCommand:
    """Tests for the sync pull command."""

    def test_sync_pull_no_cid_uses_ipns(self):
        """Test sync pull with no CID attempts IPNS auto-resolve."""
        runner = CliRunner()

        with patch("mcli.lib.ipfs_utils.ensure_daemon_running", return_value=False):
            result = runner.invoke(sync_group, ["pull"])

        # Should exit cleanly but report daemon failure or IPNS error
        assert result.exit_code in [0, 1]
        assert (
            "daemon" in result.output.lower()
            or "ipns" in result.output.lower()
            or "sync" in result.output.lower()
        )

    def test_sync_pull_invalid_cid(self):
        """Test sync pull with invalid CID format."""
        runner = CliRunner()

        with patch("mcli.app.sync_cmd._ipfs_daemon_running", return_value=True):
            result = runner.invoke(sync_group, ["pull", "invalid-cid-format"])

            # Should handle gracefully
            assert result.exit_code in [0, 1]


class TestSyncVerifyCommand:
    """Tests for the sync verify command."""

    def test_sync_verify_lockfile(self, tmp_path):
        """Test sync verify on local lockfile."""
        runner = CliRunner()

        # Create a lockfile
        workflows_dir = tmp_path / "workflows"
        workflows_dir.mkdir()
        lockfile = workflows_dir / "mcli.lock.json"
        lockfile.write_text(json.dumps({"version": "1.0", "commands": {}}))

        with patch("mcli.app.sync_cmd.get_custom_commands_dir", return_value=workflows_dir):
            result = runner.invoke(sync_group, ["verify"])

            # Exit code 2 means missing required argument (CID), which is expected
            assert result.exit_code in [0, 1, 2]


class TestSyncInfoCommand:
    """Tests for the sync info command."""

    def test_sync_info_shows_paths(self, tmp_path):
        """Test sync info displays configuration paths."""
        runner = CliRunner()

        with (
            patch("mcli.app.sync_cmd.get_custom_commands_dir", return_value=tmp_path),
            patch("mcli.lib.paths.get_mcli_home", return_value=tmp_path),
        ):
            result = runner.invoke(sync_group, ["info"])

            assert result.exit_code == 0
            # Should show some configuration info


class TestSyncTeardownCommand:
    """Tests for the sync teardown command."""

    def test_sync_teardown_requires_confirmation(self, tmp_path):
        """Test sync teardown requires confirmation."""
        runner = CliRunner()

        workflows_dir = tmp_path / "workflows"
        workflows_dir.mkdir()

        with patch("mcli.app.sync_cmd.get_custom_commands_dir", return_value=workflows_dir):
            # Without confirmation, should not delete
            result = runner.invoke(sync_group, ["teardown"])

            # Should either ask for confirmation or show help
            assert result.exit_code in [0, 1]

    def test_sync_teardown_with_force(self, tmp_path):
        """Test sync teardown with --force flag."""
        runner = CliRunner()

        workflows_dir = tmp_path / "workflows"
        workflows_dir.mkdir()
        (workflows_dir / "test.py").write_text("# test")

        with patch("mcli.app.sync_cmd.get_custom_commands_dir", return_value=workflows_dir):
            result = runner.invoke(sync_group, ["teardown", "--force"])

            # Should handle the teardown
            assert result.exit_code in [0, 1]


class TestSyncFailureExitCodes:
    """Regression (#284): a failing sync command must exit non-zero.

    Click discards a command's return value, so ``return 1`` exited 0.
    """

    @staticmethod
    def _workflows_with_script(tmp_path):
        workflows_dir = tmp_path / "workflows"
        workflows_dir.mkdir()
        (workflows_dir / "c.py").write_text(
            "#!/usr/bin/env python3\n# @description: c\n# @version: 1.0.0\nprint('x')\n"
        )
        return workflows_dir

    @staticmethod
    def _workflows_with_lockfile(tmp_path):
        workflows_dir = TestSyncFailureExitCodes._workflows_with_script(tmp_path)
        with patch("mcli.app.sync_cmd.get_custom_commands_dir", return_value=workflows_dir):
            assert CliRunner().invoke(sync_group, ["update"]).exit_code == 0
        return workflows_dir

    def test_init_exits_1_when_ipfs_not_installed(self):
        with patch("mcli.app.sync_cmd._ipfs_installed", return_value=False):
            result = CliRunner().invoke(sync_group, ["init"])
        assert result.exit_code == 1, result.output
        assert "not installed" in result.output.lower()

    def test_init_install_exits_1_off_macos(self, monkeypatch):
        monkeypatch.setattr("mcli.app.sync_cmd.sys.platform", "linux")
        with patch("mcli.app.sync_cmd._ipfs_installed", return_value=False):
            result = CliRunner().invoke(sync_group, ["init", "--install"])
        assert result.exit_code == 1, result.output

    def test_init_install_exits_1_when_brew_fails(self, monkeypatch):
        monkeypatch.setattr("mcli.app.sync_cmd.sys.platform", "darwin")
        with (
            patch("mcli.app.sync_cmd._ipfs_installed", return_value=False),
            patch("mcli.app.sync_cmd.subprocess.run", return_value=MagicMock(returncode=1)),
        ):
            result = CliRunner().invoke(sync_group, ["init", "--install"])
        assert result.exit_code == 1, result.output

    def test_init_exits_1_when_ipfs_init_fails(self):
        with (
            patch("mcli.app.sync_cmd._ipfs_installed", return_value=True),
            patch("mcli.app.sync_cmd._ipfs_initialized", return_value=False),
            patch(
                "mcli.app.sync_cmd.subprocess.run",
                return_value=MagicMock(returncode=1, stderr="boom"),
            ),
        ):
            result = CliRunner().invoke(sync_group, ["init"])
        assert result.exit_code == 1, result.output

    def test_update_exits_1_when_lockfile_save_fails(self, tmp_path):
        workflows_dir = self._workflows_with_script(tmp_path)
        with (
            patch("mcli.app.sync_cmd.get_custom_commands_dir", return_value=workflows_dir),
            patch("mcli.app.sync_cmd.ScriptLoader.save_lockfile", return_value=False),
        ):
            result = CliRunner().invoke(sync_group, ["update"])
        assert result.exit_code == 1, result.output

    def test_diff_exits_1_without_lockfile(self, tmp_path):
        with patch("mcli.app.sync_cmd.get_custom_commands_dir", return_value=tmp_path):
            result = CliRunner().invoke(sync_group, ["diff"])
        assert result.exit_code == 1, result.output

    def test_diff_exits_0_with_lockfile(self, tmp_path):
        workflows_dir = self._workflows_with_lockfile(tmp_path)
        with patch("mcli.app.sync_cmd.get_custom_commands_dir", return_value=workflows_dir):
            result = CliRunner().invoke(sync_group, ["diff"])
        assert result.exit_code == 0, result.output

    def test_show_exits_1_without_lockfile(self, tmp_path):
        with patch("mcli.app.sync_cmd.get_custom_commands_dir", return_value=tmp_path):
            result = CliRunner().invoke(sync_group, ["show"])
        assert result.exit_code == 1, result.output

    def test_show_exits_1_for_unknown_script(self, tmp_path):
        workflows_dir = self._workflows_with_lockfile(tmp_path)
        with patch("mcli.app.sync_cmd.get_custom_commands_dir", return_value=workflows_dir):
            result = CliRunner().invoke(sync_group, ["show", "nosuch"])
        assert result.exit_code == 1, result.output

    def test_show_exits_0_for_known_script(self, tmp_path):
        workflows_dir = self._workflows_with_lockfile(tmp_path)
        with patch("mcli.app.sync_cmd.get_custom_commands_dir", return_value=workflows_dir):
            result = CliRunner().invoke(sync_group, ["show", "c"])
        assert result.exit_code == 0, result.output

    def test_push_exits_1_without_lockfile(self, tmp_path):
        with (
            patch("mcli.app.sync_cmd.get_custom_commands_dir", return_value=tmp_path),
            patch("mcli.lib.ipfs_utils.ensure_daemon_running", return_value=True) as ensure,
        ):
            result = CliRunner().invoke(sync_group, ["push"])
        assert result.exit_code == 1, result.output
        ensure.assert_not_called()

    def test_push_exits_1_when_daemon_unavailable(self, tmp_path):
        workflows_dir = self._workflows_with_lockfile(tmp_path)
        with (
            patch("mcli.app.sync_cmd.get_custom_commands_dir", return_value=workflows_dir),
            patch("mcli.lib.ipfs_utils.ensure_daemon_running", return_value=False),
        ):
            result = CliRunner().invoke(sync_group, ["push"])
        assert result.exit_code == 1, result.output

    def test_push_exits_1_when_upload_fails(self, tmp_path):
        workflows_dir = self._workflows_with_lockfile(tmp_path)
        with (
            patch("mcli.app.sync_cmd.get_custom_commands_dir", return_value=workflows_dir),
            patch("mcli.lib.ipfs_utils.ensure_daemon_running", return_value=True),
            patch("mcli.lib.ipfs_sync.IPFSSync") as mock_cls,
        ):
            mock_cls.return_value.push.return_value = None
            result = CliRunner().invoke(sync_group, ["push"])
        assert result.exit_code == 1, result.output

    def test_push_exits_0_on_success(self, tmp_path):
        workflows_dir = self._workflows_with_lockfile(tmp_path)
        with (
            patch("mcli.app.sync_cmd.get_custom_commands_dir", return_value=workflows_dir),
            patch("mcli.lib.ipfs_utils.ensure_daemon_running", return_value=True),
            patch("mcli.lib.ipns_manager.get_sync_key", return_value=None),
            patch("mcli.lib.ipfs_sync.IPFSSync") as mock_cls,
        ):
            mock_cls.return_value.push.return_value = "QmCid"
            result = CliRunner().invoke(sync_group, ["push"])
        assert result.exit_code == 0, result.output

    def test_pull_exits_1_when_cid_cannot_be_retrieved(self):
        with patch("mcli.lib.ipfs_sync.IPFSSync") as mock_cls:
            mock_cls.return_value.pull.return_value = None
            result = CliRunner().invoke(sync_group, ["pull", "QmBogus"])
        assert result.exit_code == 1, result.output

    def test_pull_without_cid_exits_1_when_daemon_unavailable(self):
        with (
            patch("mcli.lib.ipfs_utils.ensure_daemon_running", return_value=False),
            patch("mcli.lib.ipfs_sync.IPFSSync"),
        ):
            result = CliRunner().invoke(sync_group, ["pull"])
        assert result.exit_code == 1, result.output

    def test_pull_without_cid_exits_1_when_ipns_does_not_resolve(self):
        with (
            patch("mcli.lib.ipfs_utils.ensure_daemon_running", return_value=True),
            patch("mcli.lib.ipns_manager.get_sync_key", return_value=None),
            patch("mcli.lib.ipfs_sync.IPFSSync") as mock_cls,
        ):
            mock_cls.return_value.resolve_latest_cid.return_value = None
            result = CliRunner().invoke(sync_group, ["pull"])
        assert result.exit_code == 1, result.output

    def test_pull_exits_1_when_script_hash_check_fails(self, tmp_path):
        with patch("mcli.lib.ipfs_sync.IPFSSync") as mock_cls:
            mock_cls.return_value.pull.return_value = {"commands": {}}
            mock_cls.return_value.pull_workflows.side_effect = ValueError("hash mismatch")
            result = CliRunner().invoke(
                sync_group,
                [
                    "pull",
                    "QmCid",
                    "-o",
                    str(tmp_path / "out.json"),
                    "-w",
                    str(tmp_path / "wf"),
                ],
            )
        assert result.exit_code == 1, result.output

    def test_pull_exits_0_on_success(self, tmp_path):
        with patch("mcli.lib.ipfs_sync.IPFSSync") as mock_cls:
            mock_cls.return_value.pull.return_value = {"commands": {}}
            result = CliRunner().invoke(
                sync_group, ["pull", "QmCid", "-o", str(tmp_path / "out.json")]
            )
        assert result.exit_code == 0, result.output

    def test_verify_exits_1_when_cid_not_accessible(self):
        with patch("mcli.lib.ipfs_sync.IPFSSync") as mock_cls:
            mock_cls.return_value.verify_cid.return_value = False
            result = CliRunner().invoke(sync_group, ["verify", "QmBogus"])
        assert result.exit_code == 1, result.output

    def test_verify_exits_0_when_cid_accessible(self):
        with patch("mcli.lib.ipfs_sync.IPFSSync") as mock_cls:
            mock_cls.return_value.verify_cid.return_value = True
            result = CliRunner().invoke(sync_group, ["verify", "QmCid"])
        assert result.exit_code == 0, result.output

    def test_now_exits_1_without_scripts(self, tmp_path):
        with patch("mcli.app.sync_cmd.get_custom_commands_dir", return_value=tmp_path):
            result = CliRunner().invoke(sync_group, ["now"])
        assert result.exit_code == 1, result.output

    def test_now_exits_1_when_lockfile_save_fails(self, tmp_path):
        workflows_dir = self._workflows_with_script(tmp_path)
        with (
            patch("mcli.app.sync_cmd.get_custom_commands_dir", return_value=workflows_dir),
            patch("mcli.app.sync_cmd.ScriptLoader.save_lockfile", return_value=False),
        ):
            result = CliRunner().invoke(sync_group, ["now"])
        assert result.exit_code == 1, result.output

    def test_now_exits_1_when_push_fails(self, tmp_path):
        workflows_dir = self._workflows_with_script(tmp_path)
        with (
            patch("mcli.app.sync_cmd.get_custom_commands_dir", return_value=workflows_dir),
            patch("mcli.lib.ipfs_utils.ensure_daemon_running", return_value=True),
            patch("mcli.lib.ipfs_sync.IPFSSync") as mock_cls,
        ):
            mock_cls.return_value.push.return_value = None
            result = CliRunner().invoke(sync_group, ["now"])
        assert result.exit_code == 1, result.output

    def test_now_without_daemon_still_exits_0(self, tmp_path):
        """Out of scope for #284: a lockfile-only sync stays a success."""
        workflows_dir = self._workflows_with_script(tmp_path)
        with (
            patch("mcli.app.sync_cmd.get_custom_commands_dir", return_value=workflows_dir),
            patch("mcli.lib.ipfs_utils.ensure_daemon_running", return_value=False),
        ):
            result = CliRunner().invoke(sync_group, ["now"])
        assert result.exit_code == 0, result.output

    @staticmethod
    def _teardown_patches(home):
        return (
            patch("mcli.lib.paths.is_git_repository", return_value=False),
            patch("mcli.lib.paths.get_mcli_home", return_value=home),
        )

    def test_teardown_answer_no_exits_0_and_keeps_files(self, tmp_path):
        workflows_dir = tmp_path / "workflows"
        workflows_dir.mkdir()
        (workflows_dir / "keep.py").write_text("# keep")
        git_patch, home_patch = self._teardown_patches(tmp_path)
        with git_patch, home_patch:
            result = CliRunner().invoke(sync_group, ["teardown", "--global"], input="n\n")
        assert result.exit_code == 0, result.output
        assert (workflows_dir / "keep.py").exists()

    def test_teardown_exits_1_when_removal_fails(self, tmp_path):
        workflows_dir = tmp_path / "workflows"
        workflows_dir.mkdir()
        git_patch, home_patch = self._teardown_patches(tmp_path)
        with (
            git_patch,
            home_patch,
            patch("mcli.app.sync_cmd.shutil.rmtree", side_effect=OSError("denied")),
        ):
            result = CliRunner().invoke(sync_group, ["teardown", "--global", "--force"])
        assert result.exit_code == 1, result.output

    def test_key_gen_exits_1_when_key_exists(self, tmp_path):
        with patch("mcli.lib.sync_key_store.get_mcli_home", return_value=tmp_path):
            assert CliRunner().invoke(sync_group, ["key", "gen"]).exit_code == 0
            result = CliRunner().invoke(sync_group, ["key", "gen"])
        assert result.exit_code == 1, result.output

    def test_key_set_exits_1_for_invalid_key(self, tmp_path):
        with patch("mcli.lib.sync_key_store.get_mcli_home", return_value=tmp_path):
            result = CliRunner().invoke(sync_group, ["key", "set", "bad"])
        assert result.exit_code == 1, result.output

    def test_key_set_exits_0_for_valid_key(self, tmp_path):
        with patch("mcli.lib.sync_key_store.get_mcli_home", return_value=tmp_path):
            result = CliRunner().invoke(sync_group, ["key", "set", "a" * 64])
        assert result.exit_code == 0, result.output

    def test_key_show_exits_1_without_key(self, tmp_path, monkeypatch):
        monkeypatch.delenv("MCLI_SYNC_KEY", raising=False)
        with patch("mcli.lib.sync_key_store.get_mcli_home", return_value=tmp_path):
            result = CliRunner().invoke(sync_group, ["key", "show"])
        assert result.exit_code == 1, result.output
