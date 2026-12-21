"""A shell workflow installs the CLI it is named for when that CLI is missing.

``gallery_dl.sh`` declares ``@requires: gallery-dl`` and then looks for the
``gallery-dl`` executable. The runner must install that executable before the
script runs. Other ``@requires`` values (system tools, prose) stay untouched.
"""

import stat
import sys
from pathlib import Path

import click
from click.testing import CliRunner

from mcli.lib.script_loader import ScriptLoader


def _script(workflows: Path, name: str, requires: str, body: str) -> Path:
    path = workflows / f"{name}.sh"
    path.write_text(f"#!/bin/sh\n# @description: test {name}\n# @requires: {requires}\n{body}\n")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


def _invoke(loader: ScriptLoader, script: Path, *args: str):
    command = loader.load_command(script)
    assert command is not None

    @click.group()
    def cli():
        pass

    cli.add_command(command)
    return CliRunner().invoke(cli, [script.stem, *args])


class TestShellCliAutoInstall:
    def setup_method(self):
        import tempfile

        self.temp_dir = tempfile.mkdtemp()
        self.workflows = Path(self.temp_dir) / "workflows"
        self.workflows.mkdir()
        self.loader = ScriptLoader(self.workflows)

    def teardown_method(self):
        import shutil

        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_missing_own_cli_is_installed_before_the_script_runs(self, monkeypatch):
        """gallery_dl / gallery-dl is installed and placed on PATH."""
        bin_dir = Path(self.temp_dir) / "uv-tool-bin"
        bin_dir.mkdir()
        calls = []

        def fake_run(cmd, **kwargs):
            import subprocess

            if cmd[:3] == ["uv", "tool", "install"]:
                calls.append(list(cmd))
                # Windows finds executables by PATHEXT, so uv installs a .exe there.
                exe = bin_dir / (
                    "mcli-test-cli.exe" if sys.platform == "win32" else "mcli-test-cli"
                )
                exe.write_text("#!/bin/sh\n")
                exe.chmod(0o755)
                return subprocess.CompletedProcess(cmd, 0, "", "")
            if cmd[:4] == ["uv", "tool", "dir", "--bin"]:
                return subprocess.CompletedProcess(cmd, 0, str(bin_dir) + "\n", "")
            raise AssertionError(cmd)

        monkeypatch.setattr("mcli.lib.pyenv.shell_tools.subprocess.run", fake_run)

        script = _script(
            self.workflows,
            "mcli_test_cli",
            "mcli-test-cli",
            'command -v mcli-test-cli || echo "MISSING"',
        )
        result = _invoke(self.loader, script)

        assert calls == [["uv", "tool", "install", "mcli-test-cli"]]
        assert result.exit_code == 0
        assert "MISSING" not in result.output
        # Git Bash on Windows prints the MSYS form (/c/...) of the path.
        if sys.platform == "win32":
            assert bin_dir.name in result.output
        else:
            assert str(bin_dir) in result.output

    def test_system_tool_requirement_is_not_installed(self, monkeypatch):
        """ghostscript is not this command's CLI, so uv is not called."""

        def fake_run(cmd, **kwargs):
            raise AssertionError(cmd)

        monkeypatch.setattr("mcli.lib.pyenv.shell_tools.subprocess.run", fake_run)
        script = _script(self.workflows, "pdfs_lossy", "ghostscript", 'echo "RAN"')
        result = _invoke(self.loader, script)

        assert result.exit_code == 0
        assert "RAN" in result.output

    def test_install_failure_stops_the_script(self, monkeypatch):
        import subprocess

        def fake_run(cmd, **kwargs):
            return subprocess.CompletedProcess(cmd, 1, "", "no such package")

        monkeypatch.setattr("mcli.lib.pyenv.shell_tools.subprocess.run", fake_run)
        script = _script(
            self.workflows,
            "mcli_test_cli",
            "mcli-test-cli",
            'echo "RAN"',
        )
        result = _invoke(self.loader, script)

        assert result.exit_code != 0
        assert "RAN" not in result.output
        assert "mcli-test-cli" in result.output
