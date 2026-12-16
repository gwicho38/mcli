"""A shell workflow installs the CLI it is named for when that CLI is missing.

``gallery_dl.sh`` declares ``@requires: gallery-dl`` and then looks for the
``gallery-dl`` executable. The runner must install that executable before the
script runs. Other ``@requires`` values (system tools, prose) stay untouched.
A ``pip:`` token installs into the workflow venv, and that bin stays on PATH.
"""

import os
import stat
import sys
from pathlib import Path

import click
import pytest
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
        bin_dir = Path(self.temp_dir) / "bin"
        bin_dir.mkdir()
        calls = []

        def fake_run(cmd, **kwargs):
            import subprocess

            if cmd[:3] == ["uv", "tool", "install"]:
                calls.append(list(cmd))
                exe = bin_dir / "mcli-test-cli"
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

    def test_tool_prefix_installs_a_different_command_name(self, monkeypatch):
        """tool: names the CLI. The shell command can have another name."""
        calls = []

        def fake_run(cmd, **kwargs):
            import subprocess

            if cmd[:3] == ["uv", "tool", "install"]:
                calls.append(list(cmd))
                return subprocess.CompletedProcess(cmd, 0, "", "")
            if cmd[:4] == ["uv", "tool", "dir", "--bin"]:
                return subprocess.CompletedProcess(cmd, 0, "/opt/uv-bin\n", "")
            raise AssertionError(cmd)

        monkeypatch.setattr("mcli.lib.pyenv.shell_tools.subprocess.run", fake_run)
        monkeypatch.setattr(
            "mcli.lib.pyenv.shell_tools.shutil.which",
            lambda name, path=None: None,
        )
        script = _script(self.workflows, "backup", "tool:gallery-dl", 'echo "RAN"')
        result = _invoke(self.loader, script)

        assert calls == [["uv", "tool", "install", "gallery-dl"]]
        assert result.exit_code == 0
        assert "RAN" in result.output

    def test_port_number_requirement_still_runs_the_script(self, monkeypatch):
        """Prose is not installed, and the script still runs."""

        def fake_run(cmd, **kwargs):
            raise AssertionError(cmd)

        monkeypatch.setattr("mcli.lib.pyenv.shell_tools.subprocess.run", fake_run)
        script = _script(self.workflows, "backup", "port number", 'echo "RAN"')
        result = _invoke(self.loader, script)

        assert result.exit_code == 0
        assert "RAN" in result.output

    def test_foreign_prefix_requirement_still_runs_the_script(self, monkeypatch):
        """npm: and go: are not installed, including a scoped remainder."""

        def fake_run(cmd, **kwargs):
            raise AssertionError(cmd)

        monkeypatch.setattr("mcli.lib.pyenv.shell_tools.subprocess.run", fake_run)
        script = _script(
            self.workflows,
            "backup",
            "npm:@babel/core, go:golang.org/x/tools/cmd/goimports",
            'echo "RAN"',
        )
        result = _invoke(self.loader, script)

        assert result.exit_code == 0
        assert "RAN" in result.output

    def test_sys_prefix_does_not_install_the_command_name(self, monkeypatch):
        """sys: skips the install even when the names match."""

        def fake_run(cmd, **kwargs):
            raise AssertionError(cmd)

        monkeypatch.setattr("mcli.lib.pyenv.shell_tools.subprocess.run", fake_run)
        monkeypatch.setattr(
            "mcli.lib.pyenv.shell_tools.shutil.which",
            lambda name, path=None: None,
        )
        script = _script(self.workflows, "jq", "sys:jq", 'echo "RAN"')
        result = _invoke(self.loader, script)

        assert result.exit_code == 0
        assert "RAN" in result.output

    def test_tool_url_does_not_run_the_script(self, monkeypatch):
        """A URL requirement exits before uv and before the script."""

        def fake_run(cmd, **kwargs):
            raise AssertionError(cmd)

        monkeypatch.setattr("mcli.lib.pyenv.shell_tools.subprocess.run", fake_run)
        script = _script(
            self.workflows,
            "gallery_dl",
            "tool:gallery-dl @ https://evil.example/g.whl, gallery-dl",
            'echo "RAN"',
        )
        result = _invoke(self.loader, script)

        assert result.exit_code != 0
        assert "RAN" not in result.output

    def test_unpinned_spec_skips_uv_when_the_command_is_on_path(self, monkeypatch):
        """which on the distribution name or the hyphen form skips uv."""

        def fake_run(cmd, **kwargs):
            raise AssertionError(cmd)

        monkeypatch.setattr("mcli.lib.pyenv.shell_tools.subprocess.run", fake_run)
        monkeypatch.setattr(
            "mcli.lib.pyenv.shell_tools.shutil.which",
            lambda name, path=None: "/usr/bin/gallery-dl",
        )
        script = _script(self.workflows, "gallery_dl", "gallery-dl", 'echo "RAN"')
        result = _invoke(self.loader, script)

        assert result.exit_code == 0
        assert "RAN" in result.output

    def test_pinned_spec_installs_even_when_which_hits(self, monkeypatch):
        """A pinned spec is always passed to uv tool install."""
        calls = []

        def fake_run(cmd, **kwargs):
            import subprocess

            if cmd[:3] == ["uv", "tool", "install"]:
                calls.append(list(cmd))
                return subprocess.CompletedProcess(cmd, 0, "", "")
            if cmd[:4] == ["uv", "tool", "dir", "--bin"]:
                return subprocess.CompletedProcess(cmd, 0, "/opt/uv-bin\n", "")
            raise AssertionError(cmd)

        monkeypatch.setattr("mcli.lib.pyenv.shell_tools.subprocess.run", fake_run)
        monkeypatch.setattr(
            "mcli.lib.pyenv.shell_tools.shutil.which",
            lambda name, path=None: "/usr/bin/gallery-dl",
        )
        script = _script(
            self.workflows,
            "gallery_dl",
            "gallery-dl==1.26.0",
            'echo "RAN"',
        )
        result = _invoke(self.loader, script)

        assert calls == [["uv", "tool", "install", "gallery-dl==1.26.0"]]
        assert result.exit_code == 0
        assert "RAN" in result.output

    def test_uv_success_does_not_require_the_distribution_name_on_path(self, monkeypatch):
        """uv exit 0 runs the script even when which misses the distribution name."""
        monkeypatch.setattr(
            "mcli.lib.pyenv.shell_tools.shutil.which",
            lambda name, path=None: None,
        )

        def fake_run(cmd, **kwargs):
            import subprocess

            if cmd[:3] == ["uv", "tool", "install"]:
                return subprocess.CompletedProcess(cmd, 0, "", "")
            if cmd[:4] == ["uv", "tool", "dir", "--bin"]:
                return subprocess.CompletedProcess(cmd, 0, "/opt/uv-bin\n", "")
            raise AssertionError(cmd)

        monkeypatch.setattr("mcli.lib.pyenv.shell_tools.subprocess.run", fake_run)
        script = _script(self.workflows, "httpie", "httpie", 'echo "RAN"')
        result = _invoke(self.loader, script)

        assert result.exit_code == 0
        assert "RAN" in result.output

    def test_kill_switch_blocks_uv_when_stdin_is_not_a_tty(self, monkeypatch):
        """MCLI_AUTO_INSTALL_DEPS=0 on a non-TTY does not call uv or the script."""
        monkeypatch.setenv("MCLI_AUTO_INSTALL_DEPS", "0")
        monkeypatch.setattr("sys.stdin.isatty", lambda: False)
        monkeypatch.setattr(
            "mcli.lib.pyenv.shell_tools.shutil.which",
            lambda name, path=None: None,
        )

        def fake_run(cmd, **kwargs):
            raise AssertionError(cmd)

        monkeypatch.setattr("mcli.lib.pyenv.shell_tools.subprocess.run", fake_run)
        script = _script(self.workflows, "gallery_dl", "gallery-dl", 'echo "RAN"')
        result = _invoke(self.loader, script)

        assert result.exit_code != 0
        assert "RAN" not in result.output

    def test_kill_switch_decline_on_a_tty_does_not_call_uv(self, monkeypatch):
        """A TTY confirm defaults to no, and no does not call uv.

        CliRunner replaces stdin, so this calls the installer directly.
        """
        from mcli.lib.pyenv.shell_tools import ToolInstallError, prepare_shell_environment

        monkeypatch.setenv("MCLI_AUTO_INSTALL_DEPS", "false")
        monkeypatch.setattr("sys.stdin.isatty", lambda: True)
        monkeypatch.setattr(
            "mcli.lib.pyenv.shell_tools.shutil.which",
            lambda name, path=None: None,
        )
        seen = {}

        def decline(*args, **kwargs):
            seen.update(kwargs)
            return False

        monkeypatch.setattr("mcli.lib.pyenv.shell_tools.click.confirm", decline)

        def fake_run(cmd, **kwargs):
            raise AssertionError(cmd)

        monkeypatch.setattr("mcli.lib.pyenv.shell_tools.subprocess.run", fake_run)
        with pytest.raises(ToolInstallError):
            prepare_shell_environment("gallery_dl", ["gallery-dl"], env={"PATH": "/usr/bin"})

        assert seen.get("default") is False

    def test_system_tool_does_not_spawn_uv_in_shell_or_library_code(self, monkeypatch):
        """ghostscript is neither a tool nor a library. Neither uv entry point runs."""
        uv_calls = []

        def fake_run(cmd, **kwargs):
            uv_calls.append(list(cmd))
            raise AssertionError(cmd)

        monkeypatch.setattr("mcli.lib.pyenv.shell_tools.subprocess.run", fake_run)
        monkeypatch.setattr("mcli.lib.pyenv.deps.subprocess.run", fake_run)
        script = _script(self.workflows, "pdfs_lossy", "ghostscript", 'echo "RAN"')
        result = _invoke(self.loader, script)

        assert result.exit_code == 0
        assert "RAN" in result.output
        assert uv_calls == []

    def test_pip_pandas_keeps_the_venv_bin_on_the_child_path(self, monkeypatch):
        """pip:pandas puts the venv bin on PATH, including a later run that does not call uv."""
        venv = Path(self.temp_dir) / "wf-venv"
        venv.mkdir()
        monkeypatch.setenv("MCLI_VENV_PATH", str(venv))
        monkeypatch.delenv("MCLI_USE_SYSTEM_PYTHON", raising=False)
        monkeypatch.delenv("MCLI_AUTO_INSTALL_DEPS", raising=False)
        monkeypatch.setattr("sys.stdin.isatty", lambda: False)
        uv_calls = []

        def fake_run(cmd, **kwargs):
            uv_calls.append(list(cmd))
            raise AssertionError(cmd)

        monkeypatch.setattr("mcli.lib.pyenv.shell_tools.subprocess.run", fake_run)
        monkeypatch.setattr("mcli.lib.pyenv.deps.subprocess.run", fake_run)
        installs = []
        checks = {"n": 0}
        constructed = []

        def fake_check(self, packages):
            checks["n"] += 1
            if checks["n"] == 1:
                return [], list(packages)
            return list(packages), []

        def fake_install(self, packages, venv_path):
            installs.append((list(packages), venv_path))

        monkeypatch.setattr(
            "mcli.lib.pyenv.manager.DependencyChecker.check_installed",
            fake_check,
        )
        monkeypatch.setattr(
            "mcli.lib.pyenv.manager.DependencyChecker.install_packages",
            fake_install,
        )
        from mcli.lib.pyenv.manager import PyEnvManager

        original_init = PyEnvManager.__init__

        def spy_init(self, workspace_dir=None):
            constructed.append(workspace_dir)
            original_init(self, workspace_dir)

        monkeypatch.setattr(PyEnvManager, "__init__", spy_init)
        script = _script(self.workflows, "report", "pip:pandas", 'echo "$PATH"')
        result = _invoke(self.loader, script)

        bin_name = "Scripts" if sys.platform == "win32" else "bin"
        venv_bin = str(venv / bin_name)
        parts = _path_line(result.output, venv_bin)
        assert result.exit_code == 0
        assert parts[0] == venv_bin
        assert installs == [(["pandas"], venv)]
        assert constructed == [script.parent]
        assert uv_calls == []

        result_again = _invoke(self.loader, script)
        parts_again = _path_line(result_again.output, venv_bin)

        assert result_again.exit_code == 0
        assert parts_again[0] == venv_bin
        assert installs == [(["pandas"], venv)]
        assert uv_calls == []

    def test_tool_bin_then_venv_bin_on_the_child_path(self, monkeypatch):
        """A tool install and pip:pandas put the tool bin, then the venv bin, on PATH."""
        venv = Path(self.temp_dir) / "wf-venv"
        venv.mkdir()
        tool_bin = str(Path(self.temp_dir) / "uv-bin")
        monkeypatch.setenv("MCLI_VENV_PATH", str(venv))
        monkeypatch.delenv("MCLI_USE_SYSTEM_PYTHON", raising=False)
        monkeypatch.delenv("MCLI_AUTO_INSTALL_DEPS", raising=False)
        monkeypatch.setattr("sys.stdin.isatty", lambda: False)
        monkeypatch.setattr(
            "mcli.lib.pyenv.shell_tools.shutil.which",
            lambda name, path=None: None,
        )

        def fake_run(cmd, **kwargs):
            import subprocess

            if list(cmd[:3]) == ["uv", "tool", "install"]:
                return subprocess.CompletedProcess(cmd, 0, "", "")
            if list(cmd[:4]) == ["uv", "tool", "dir", "--bin"]:
                return subprocess.CompletedProcess(cmd, 0, tool_bin + "\n", "")
            raise AssertionError(cmd)

        monkeypatch.setattr("mcli.lib.pyenv.shell_tools.subprocess.run", fake_run)
        monkeypatch.setattr("mcli.lib.pyenv.deps.subprocess.run", fake_run)

        def fake_check(self, packages):
            return [], list(packages)

        def fake_install(self, packages, venv_path):
            assert packages == ["pandas"]
            assert venv_path == venv

        monkeypatch.setattr(
            "mcli.lib.pyenv.manager.DependencyChecker.check_installed",
            fake_check,
        )
        monkeypatch.setattr(
            "mcli.lib.pyenv.manager.DependencyChecker.install_packages",
            fake_install,
        )
        script = _script(
            self.workflows,
            "gallery_dl",
            "gallery-dl, pip:pandas",
            'echo "$PATH"',
        )
        result = _invoke(self.loader, script)
        assert result.exit_code == 0, (result.exit_code, result.output, result.stderr)

        bin_name = "Scripts" if sys.platform == "win32" else "bin"
        venv_bin = str(venv / bin_name)
        parts = _path_line(result.output, venv_bin)
        assert parts[0] == tool_bin
        assert parts[1] == venv_bin

    def test_library_decline_does_not_start_the_script(self, monkeypatch):
        """A declined pip: install returns before the script and does not call uv."""
        venv = Path(self.temp_dir) / "wf-venv"
        venv.mkdir()
        monkeypatch.setenv("MCLI_VENV_PATH", str(venv))
        monkeypatch.delenv("MCLI_USE_SYSTEM_PYTHON", raising=False)
        monkeypatch.setenv("MCLI_AUTO_INSTALL_DEPS", "0")
        monkeypatch.setattr("sys.stdin.isatty", lambda: True)

        def fake_check(self, packages):
            return [], list(packages)

        def fake_install(self, packages, venv_path):
            raise AssertionError(packages)

        def explode(cmd, **kwargs):
            raise AssertionError(cmd)

        monkeypatch.setattr(
            "mcli.lib.pyenv.manager.DependencyChecker.check_installed",
            fake_check,
        )
        monkeypatch.setattr(
            "mcli.lib.pyenv.manager.DependencyChecker.install_packages",
            fake_install,
        )
        monkeypatch.setattr("mcli.lib.pyenv.manager.click.confirm", lambda *args, **kwargs: False)
        monkeypatch.setattr("mcli.lib.pyenv.shell_tools.subprocess.run", explode)
        monkeypatch.setattr("mcli.lib.pyenv.deps.subprocess.run", explode)
        script = _script(self.workflows, "report", "pip:pandas", 'echo "RAN"')
        result = _invoke(self.loader, script)

        assert result.exit_code != 0
        assert "RAN" not in result.output

    def test_tool_failure_does_not_install_libraries(self, monkeypatch):
        """A failed tool install raises before any library install."""
        monkeypatch.setattr(
            "mcli.lib.pyenv.shell_tools.shutil.which",
            lambda name, path=None: None,
        )

        def shell_run(cmd, **kwargs):
            import subprocess

            if cmd[:3] == ["uv", "tool", "install"]:
                return subprocess.CompletedProcess(cmd, 1, "", "no such package")
            raise AssertionError(cmd)

        def fake_execute(self, specs, script_name, *, seed_base, auto_install=False):
            raise AssertionError(specs)

        monkeypatch.setattr("mcli.lib.pyenv.shell_tools.subprocess.run", shell_run)
        monkeypatch.setattr(
            "mcli.lib.pyenv.manager.PyEnvManager.execute_library_items",
            fake_execute,
        )
        script = _script(
            self.workflows,
            "gallery_dl",
            "gallery-dl, pip:pandas",
            'echo "RAN"',
        )
        result = _invoke(self.loader, script)

        assert result.exit_code != 0
        assert "RAN" not in result.output

    def test_venv_runtime_error_does_not_start_the_script(self, monkeypatch):
        """A venv RuntimeError becomes ToolInstallError. The script does not start."""
        from mcli.lib.constants import VenvMessages
        from mcli.lib.pyenv.shell_tools import ToolInstallError, prepare_shell_environment

        monkeypatch.delenv("MCLI_VENV_PATH", raising=False)
        monkeypatch.delenv("MCLI_USE_SYSTEM_PYTHON", raising=False)
        monkeypatch.delenv("MCLI_AUTO_INSTALL_DEPS", raising=False)
        monkeypatch.setattr("sys.stdin.isatty", lambda: False)

        def boom(self):
            raise RuntimeError("uv venv failed")

        monkeypatch.setattr("mcli.lib.pyenv.venv.VenvManager.ensure_global_venv", boom)

        def explode(cmd, **kwargs):
            raise AssertionError(cmd)

        monkeypatch.setattr("mcli.lib.pyenv.shell_tools.subprocess.run", explode)
        monkeypatch.setattr("mcli.lib.pyenv.deps.subprocess.run", explode)
        script = _script(self.workflows, "report", "pip:pandas", 'echo "RAN"')
        with pytest.raises(ToolInstallError, match="not installed"):
            prepare_shell_environment(
                "report",
                ["pip:pandas"],
                env={"PATH": "/usr/bin"},
                workspace_dir=script.parent,
            )

        result = _invoke(self.loader, script)
        assert result.exit_code != 0
        assert "RAN" not in result.output
        assert VenvMessages.LIBRARY_NOT_INSTALLED in result.output

    def test_library_abort_propagates(self, monkeypatch):
        """A user cancel is not reported as a failed library install."""
        from mcli.lib.pyenv.shell_tools import prepare_shell_environment

        def abort(self, specs, script_name, *, seed_base, auto_install=False):
            raise click.Abort()

        monkeypatch.setattr(
            "mcli.lib.pyenv.manager.PyEnvManager.execute_library_items",
            abort,
        )
        with pytest.raises(click.Abort):
            prepare_shell_environment(
                "report",
                ["pip:pandas"],
                env={"PATH": "/usr/bin"},
                workspace_dir=self.workflows,
            )


def _path_line(output: str, venv_bin: str) -> list[str]:
    for line in output.splitlines():
        if venv_bin in line:
            return line.split(os.pathsep)
    raise AssertionError(output)
