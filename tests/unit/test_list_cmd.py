"""Unit tests for the mcli list command exit codes (#284)."""

from unittest.mock import patch

from click.testing import CliRunner

from mcli.app.list_cmd import list_cmd


def test_list_error_exits_1():
    with patch("mcli.app.list_cmd.list_registered_workspaces", side_effect=OSError("boom")):
        result = CliRunner().invoke(list_cmd, ["--workspaces"])
    assert result.exit_code == 1, result.output
    assert "boom" in result.output


def test_list_workspaces_success_exits_0():
    with patch("mcli.app.list_cmd.list_registered_workspaces", return_value=[]):
        result = CliRunner().invoke(list_cmd, ["--workspaces"])
    assert result.exit_code == 0, result.output
