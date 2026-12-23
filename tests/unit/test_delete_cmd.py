"""Unit tests for the mcli rm (delete) command exit codes (#284)."""

from unittest.mock import patch

import pytest
from click.testing import CliRunner

from mcli.app.delete_cmd import rm


@pytest.fixture
def workflows_dir(tmp_path):
    path = tmp_path / "workflows"
    path.mkdir()
    (path / "doomed.py").write_text("print('x')\n")
    return path


def _invoke(workflows_dir, args, **kwargs):
    with patch("mcli.app.delete_cmd.get_custom_commands_dir", return_value=workflows_dir):
        return CliRunner().invoke(rm, args, **kwargs)


def test_rm_missing_command_exits_1(workflows_dir):
    result = _invoke(workflows_dir, ["nosuch"])
    assert result.exit_code == 1, result.output


def test_rm_failed_unlink_exits_1(workflows_dir):
    with patch("pathlib.Path.unlink", side_effect=OSError("denied")):
        result = _invoke(workflows_dir, ["doomed", "-y"])
    assert result.exit_code == 1, result.output


def test_rm_answer_no_exits_0_and_keeps_file(workflows_dir):
    result = _invoke(workflows_dir, ["doomed"], input="n\n")
    assert result.exit_code == 0, result.output
    assert (workflows_dir / "doomed.py").exists()


def test_rm_success_exits_0(workflows_dir):
    result = _invoke(workflows_dir, ["doomed", "-y"])
    assert result.exit_code == 0, result.output
    assert not (workflows_dir / "doomed.py").exists()
