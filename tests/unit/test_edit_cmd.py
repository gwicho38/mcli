"""Unit tests for the mcli edit command exit codes (#284)."""

import json
from unittest.mock import MagicMock, patch

import pytest
from click.testing import CliRunner

from mcli.app.edit_cmd import edit


@pytest.fixture
def workflows_dir(tmp_path):
    path = tmp_path / "workflows"
    path.mkdir()
    return path


def _invoke(workflows_dir, args, editor_returncode=0, edit_to=None, **kwargs):
    """Invoke `mcli edit` with a fake editor that may rewrite the file it opens."""

    def fake_editor(cmd, *a, **kw):
        if edit_to is not None:
            with open(cmd[1], "w") as f:
                f.write(edit_to)
        return MagicMock(returncode=editor_returncode)

    manager = MagicMock(commands_dir=workflows_dir)
    with (
        patch("mcli.app.edit_cmd.get_custom_commands_dir", return_value=workflows_dir),
        patch("mcli.app.edit_cmd.get_command_manager", return_value=manager),
        patch("mcli.app.edit_cmd.subprocess.run", side_effect=fake_editor),
    ):
        return CliRunner().invoke(edit, args, **kwargs)


def test_edit_missing_command_exits_1(workflows_dir):
    result = _invoke(workflows_dir, ["nosuch", "-e", "true"])
    assert result.exit_code == 1, result.output


def test_edit_native_script_passes_on_editor_exit_code(workflows_dir):
    (workflows_dir / "tool.sh").write_text("echo hi\n")
    result = _invoke(workflows_dir, ["tool", "-e", "vi"], editor_returncode=3)
    assert result.exit_code == 3, result.output


def test_edit_native_script_success_exits_0(workflows_dir):
    (workflows_dir / "tool.sh").write_text("echo hi\n")
    result = _invoke(workflows_dir, ["tool", "-e", "vi"])
    assert result.exit_code == 0, result.output


def test_edit_unreadable_legacy_json_exits_1(workflows_dir):
    (workflows_dir / "legacy.json").write_text("{not json")
    result = _invoke(workflows_dir, ["legacy", "-e", "vi"])
    assert result.exit_code == 1, result.output


def test_edit_legacy_json_without_code_exits_1(workflows_dir):
    (workflows_dir / "legacy.json").write_text(json.dumps({"name": "legacy"}))
    result = _invoke(workflows_dir, ["legacy", "-e", "vi"])
    assert result.exit_code == 1, result.output


def test_edit_syntax_error_declined_exits_1_and_keeps_old_code(workflows_dir):
    command_file = workflows_dir / "legacy.json"
    command_file.write_text(json.dumps({"code": "print('ok')\n"}))
    result = _invoke(workflows_dir, ["legacy", "-e", "vi"], edit_to="def (:\n", input="n\n")
    assert result.exit_code == 1, result.output
    assert json.loads(command_file.read_text())["code"] == "print('ok')\n"


def test_edit_legacy_json_saved_exits_0(workflows_dir):
    command_file = workflows_dir / "legacy.json"
    command_file.write_text(json.dumps({"code": "print('ok')\n"}))
    result = _invoke(workflows_dir, ["legacy", "-e", "vi"], edit_to="print('new')\n")
    assert result.exit_code == 0, result.output
    assert json.loads(command_file.read_text())["code"] == "print('new')\n"
