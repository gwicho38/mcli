"""
Unit tests for mcli.lib.pyenv module.

Tests Python virtual environment management for workflow execution.
"""

import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

import pytest


class TestVenvManager:
    """Test suite for VenvManager class."""

    def test_find_local_venv_with_dot_venv(self):
        """Test finding .venv directory."""
        from mcli.lib.pyenv import VenvManager

        with tempfile.TemporaryDirectory() as tmpdir:
            workspace = Path(tmpdir)
            venv_dir = workspace / ".venv"
            venv_dir.mkdir()

            # Create a valid venv structure
            if sys.platform == "win32":
                bin_dir = venv_dir / "Scripts"
                python_name = "python.exe"
            else:
                bin_dir = venv_dir / "bin"
                python_name = "python"

            bin_dir.mkdir()
            (bin_dir / python_name).touch()

            manager = VenvManager()
            result = manager.find_local_venv(workspace)

            assert result == venv_dir

    def test_find_local_venv_with_venv(self):
        """Test finding venv directory."""
        from mcli.lib.pyenv import VenvManager

        with tempfile.TemporaryDirectory() as tmpdir:
            workspace = Path(tmpdir)
            venv_dir = workspace / "venv"
            venv_dir.mkdir()

            # Create a valid venv structure
            if sys.platform == "win32":
                bin_dir = venv_dir / "Scripts"
                python_name = "python.exe"
            else:
                bin_dir = venv_dir / "bin"
                python_name = "python"

            bin_dir.mkdir()
            (bin_dir / python_name).touch()

            manager = VenvManager()
            result = manager.find_local_venv(workspace)

            assert result == venv_dir

    def test_find_local_venv_none_found(self):
        """Test when no venv is found."""
        from mcli.lib.pyenv import VenvManager

        with tempfile.TemporaryDirectory() as tmpdir:
            workspace = Path(tmpdir)

            manager = VenvManager()
            result = manager.find_local_venv(workspace)

            assert result is None

    def test_find_local_venv_invalid_venv_structure(self):
        """Test that invalid venv structure is not detected."""
        from mcli.lib.pyenv import VenvManager

        with tempfile.TemporaryDirectory() as tmpdir:
            workspace = Path(tmpdir)
            venv_dir = workspace / ".venv"
            venv_dir.mkdir()
            # No bin/python - invalid structure

            manager = VenvManager()
            result = manager.find_local_venv(workspace)

            assert result is None

    def test_get_global_venv_path(self):
        """Test global venv path resolution."""
        from mcli.lib.pyenv import VenvManager

        with tempfile.TemporaryDirectory() as tmpdir:
            mcli_home = Path(tmpdir) / "mcli"

            with patch.dict(os.environ, {"MCLI_HOME": str(mcli_home)}):
                manager = VenvManager()
                result = manager.get_global_venv_path()

                assert result == mcli_home / "venv"

    def test_get_python_from_venv_unix(self):
        """Test getting Python path from venv on Unix."""
        from mcli.lib.pyenv import VenvManager

        with tempfile.TemporaryDirectory() as tmpdir:
            venv_path = Path(tmpdir) / "venv"

            manager = VenvManager()
            manager._is_windows = False
            result = manager.get_python_from_venv(venv_path)

            assert result == venv_path / "bin" / "python"

    def test_get_python_from_venv_windows(self):
        """Test getting Python path from venv on Windows."""
        from mcli.lib.pyenv import VenvManager

        with tempfile.TemporaryDirectory() as tmpdir:
            venv_path = Path(tmpdir) / "venv"

            manager = VenvManager()
            manager._is_windows = True
            result = manager.get_python_from_venv(venv_path)

            assert result == venv_path / "Scripts" / "python.exe"

    def test_is_uv_available(self):
        """Test uv availability check."""
        from mcli.lib.pyenv import VenvManager

        # This test just verifies the method runs without error
        # The actual result depends on whether uv is installed
        result = VenvManager.is_uv_available()
        assert isinstance(result, bool)

    def test_get_venv_env_vars(self):
        """Test environment variables for venv activation."""
        from mcli.lib.pyenv import VenvManager

        with tempfile.TemporaryDirectory() as tmpdir:
            venv_path = Path(tmpdir) / "venv"
            venv_path.mkdir()

            manager = VenvManager()
            manager._is_windows = False
            result = manager.get_venv_env_vars(venv_path)

            assert result["VIRTUAL_ENV"] == str(venv_path)
            assert str(venv_path / "bin") in result["PATH"]
            assert "PYTHONHOME" not in result

    def test_create_venv_clears_existing_dir(self):
        """create_venv must pass --clear so a partial/corrupt venv is recreated.

        Regression: when ~/.mcli/venv exists with pyvenv.cfg but no bin/python,
        `uv venv <path>` aborts with "A virtual environment already exists".
        Passing --clear lets uv recreate over the existing directory.
        """
        from unittest.mock import MagicMock

        from mcli.lib.pyenv import VenvManager

        with tempfile.TemporaryDirectory() as tmpdir:
            venv_path = Path(tmpdir) / "venv"

            manager = VenvManager()

            completed = MagicMock(returncode=0, stdout="", stderr="")
            with patch.object(VenvManager, "is_uv_available", return_value=True):
                with patch(
                    "mcli.lib.pyenv.venv.subprocess.run", return_value=completed
                ) as mock_run:
                    assert manager.create_venv(venv_path) is True

            cmd = mock_run.call_args[0][0]
            assert cmd[:3] == ["uv", "venv", "--clear"], cmd
            assert str(venv_path) in cmd


class TestDependencyChecker:
    """Test suite for DependencyChecker class."""

    def test_parse_requires_simple(self):
        """Test parsing simple requirements."""
        from mcli.lib.pyenv import DependencyChecker

        checker = DependencyChecker(Path(sys.executable))
        result = checker.parse_requires(["pandas", "numpy"])

        assert result == ["pandas", "numpy"]

    def test_parse_requires_comma_separated(self):
        """Test parsing comma-separated requirements."""
        from mcli.lib.pyenv import DependencyChecker

        checker = DependencyChecker(Path(sys.executable))
        result = checker.parse_requires(["pandas, numpy", "requests"])

        assert result == ["pandas", "numpy", "requests"]

    def test_parse_requires_with_whitespace(self):
        """Test parsing requirements with extra whitespace."""
        from mcli.lib.pyenv import DependencyChecker

        checker = DependencyChecker(Path(sys.executable))
        result = checker.parse_requires(["  pandas  ", "  numpy,  requests  "])

        assert result == ["pandas", "numpy", "requests"]

    def test_extract_package_name(self):
        """Test extracting package name from spec."""
        from mcli.lib.pyenv import DependencyChecker

        checker = DependencyChecker(Path(sys.executable))

        assert checker._extract_package_name("pandas") == "pandas"
        assert checker._extract_package_name("pandas>=1.0.0") == "pandas"
        assert checker._extract_package_name("numpy==1.21.0") == "numpy"
        assert checker._extract_package_name("scikit-learn>=0.24") == "scikit-learn"

    def test_normalize_package_name(self):
        """Test package name normalization."""
        from mcli.lib.pyenv import DependencyChecker

        checker = DependencyChecker(Path(sys.executable))

        assert checker._normalize_package_name("Pandas") == "pandas"
        assert checker._normalize_package_name("scikit_learn") == "scikit-learn"
        assert checker._normalize_package_name("scikit-learn") == "scikit-learn"
        assert checker._normalize_package_name("NUMPY") == "numpy"

    def test_check_version_constraint_exact(self):
        """Test exact version constraint checking."""
        from mcli.lib.pyenv import DependencyChecker

        checker = DependencyChecker(Path(sys.executable))

        assert checker._check_version_constraint("pandas==1.0.0", "1.0.0") is True
        assert checker._check_version_constraint("pandas==1.0.0", "2.0.0") is False

    def test_check_version_constraint_other(self):
        """Test non-exact version constraints (should pass if installed)."""
        from mcli.lib.pyenv import DependencyChecker

        checker = DependencyChecker(Path(sys.executable))

        # Non-exact constraints should return True (defer to pip)
        assert checker._check_version_constraint("pandas>=1.0.0", "1.5.0") is True
        assert checker._check_version_constraint("pandas", "1.0.0") is True

    def test_merge_base_runtime_adds_missing(self):
        """merge_base_runtime appends base packages not already present."""
        from mcli.lib.pyenv import DependencyChecker

        checker = DependencyChecker(Path(sys.executable))

        assert checker.merge_base_runtime([], ["click"]) == ["click"]
        assert checker.merge_base_runtime(["rich"], ["click"]) == ["rich", "click"]

    def test_merge_base_runtime_no_duplicate(self):
        """Base packages already declared (any form) are not duplicated."""
        from mcli.lib.pyenv import DependencyChecker

        checker = DependencyChecker(Path(sys.executable))

        # bare, version-pinned, and normalized-name variants all suppress the add
        assert checker.merge_base_runtime(["click"], ["click"]) == ["click"]
        assert checker.merge_base_runtime(["click>=8.0.0"], ["click"]) == ["click>=8.0.0"]
        assert checker.merge_base_runtime(["Click"], ["click"]) == ["Click"]


class TestPyEnvManager:
    """Test suite for PyEnvManager class."""

    def test_resolve_environment_local_venv(self):
        """Test resolving environment with local venv."""
        from mcli.lib.pyenv import PyEnvManager

        with tempfile.TemporaryDirectory() as tmpdir:
            workspace = Path(tmpdir)
            venv_dir = workspace / ".venv"
            venv_dir.mkdir()

            # Create valid venv structure
            if sys.platform == "win32":
                bin_dir = venv_dir / "Scripts"
                python_name = "python.exe"
            else:
                bin_dir = venv_dir / "bin"
                python_name = "python"

            bin_dir.mkdir()
            (bin_dir / python_name).touch()

            manager = PyEnvManager(workspace_dir=workspace)
            venv_path, source = manager.resolve_environment()

            assert source == "local"
            assert venv_path == venv_dir

    def test_resolve_environment_global_fallback(self):
        """Test resolving environment falls back to global."""
        from mcli.lib.pyenv import PyEnvManager

        with tempfile.TemporaryDirectory() as tmpdir:
            workspace = Path(tmpdir)
            mcli_home = Path(tmpdir) / "mcli_home"

            # Clear any override env vars
            env = os.environ.copy()
            env.pop("MCLI_VENV_PATH", None)
            env.pop("MCLI_USE_SYSTEM_PYTHON", None)
            env["MCLI_HOME"] = str(mcli_home)

            with patch.dict(os.environ, env, clear=True):
                manager = PyEnvManager(workspace_dir=workspace)
                venv_path, source = manager.resolve_environment()

                assert source == "global"
                assert venv_path == mcli_home / "venv"

    def test_resolve_environment_system_python(self):
        """Test resolving environment with system Python override."""
        from mcli.lib.pyenv import PyEnvManager

        with tempfile.TemporaryDirectory() as tmpdir:
            workspace = Path(tmpdir)

            with patch.dict(os.environ, {"MCLI_USE_SYSTEM_PYTHON": "true"}):
                manager = PyEnvManager(workspace_dir=workspace)
                venv_path, source = manager.resolve_environment()

                assert source == "system"
                assert venv_path is None

    def test_resolve_environment_override(self):
        """Test resolving environment with explicit override."""
        from mcli.lib.pyenv import PyEnvManager

        with tempfile.TemporaryDirectory() as tmpdir:
            workspace = Path(tmpdir)
            override_venv = Path(tmpdir) / "override_venv"
            override_venv.mkdir()

            with patch.dict(os.environ, {"MCLI_VENV_PATH": str(override_venv)}):
                manager = PyEnvManager(workspace_dir=workspace)
                venv_path, source = manager.resolve_environment()

                assert source == "override"
                assert venv_path == override_venv

    def test_get_python_executable_system(self):
        """Test getting Python executable when using system Python."""
        from mcli.lib.pyenv import PyEnvManager

        with tempfile.TemporaryDirectory() as tmpdir:
            workspace = Path(tmpdir)

            with patch.dict(os.environ, {"MCLI_USE_SYSTEM_PYTHON": "true"}):
                manager = PyEnvManager(workspace_dir=workspace)
                result = manager.get_python_executable()

                assert result == Path(sys.executable)

    def test_get_status(self):
        """Test getting environment status."""
        from mcli.lib.pyenv import PyEnvManager

        with tempfile.TemporaryDirectory() as tmpdir:
            workspace = Path(tmpdir)

            with patch.dict(os.environ, {"MCLI_USE_SYSTEM_PYTHON": "true"}):
                manager = PyEnvManager(workspace_dir=workspace)
                status = manager.get_status()

                assert "source" in status
                assert "python" in status
                assert status["source"] == "system"


class TestCheckAndInstallDeps:
    """Tests for PyEnvManager.check_and_install_deps non-interactive behavior."""

    def test_auto_installs_when_stdin_not_tty(self):
        """Auto-install deps when stdin is not a TTY (non-interactive)."""
        from mcli.lib.pyenv import PyEnvManager

        with tempfile.TemporaryDirectory() as tmpdir:
            workspace = Path(tmpdir)

            with patch.dict(os.environ, {"MCLI_USE_SYSTEM_PYTHON": "true"}):
                manager = PyEnvManager(workspace_dir=workspace)

                with (
                    patch.object(manager, "resolve_environment", return_value=(None, "system")),
                    patch.object(
                        manager, "get_python_executable", return_value=Path(sys.executable)
                    ),
                    patch("mcli.lib.pyenv.manager.DependencyChecker") as mock_checker_cls,
                    patch("sys.stdin") as mock_stdin,
                ):
                    mock_stdin.isatty.return_value = False
                    mock_checker = mock_checker_cls.return_value
                    mock_checker.parse_requires.return_value = ["fake-pkg"]
                    mock_checker.check_installed.return_value = ([], ["fake-pkg"])
                    mock_checker.install_packages.return_value = None

                    result = manager.check_and_install_deps(["fake-pkg"], "test_script")

                    assert result is True
                    mock_checker.install_packages.assert_called_once()

    def test_prompts_when_stdin_is_tty(self):
        """Prompt user when stdin IS a TTY (interactive)."""
        from mcli.lib.pyenv import PyEnvManager

        with tempfile.TemporaryDirectory() as tmpdir:
            workspace = Path(tmpdir)

            with patch.dict(os.environ, {"MCLI_USE_SYSTEM_PYTHON": "true"}):
                manager = PyEnvManager(workspace_dir=workspace)

                with (
                    patch.object(manager, "resolve_environment", return_value=(None, "system")),
                    patch.object(
                        manager, "get_python_executable", return_value=Path(sys.executable)
                    ),
                    patch("mcli.lib.pyenv.manager.DependencyChecker") as mock_checker_cls,
                    patch("sys.stdin") as mock_stdin,
                    patch("click.confirm", return_value=False) as mock_confirm,
                ):
                    mock_stdin.isatty.return_value = True
                    mock_checker = mock_checker_cls.return_value
                    mock_checker.parse_requires.return_value = ["fake-pkg"]
                    mock_checker.check_installed.return_value = ([], ["fake-pkg"])

                    result = manager.check_and_install_deps(["fake-pkg"], "test_script")

                    assert result is False
                    mock_confirm.assert_called_once()

    def test_base_runtime_installed_when_no_requires(self):
        """Even with no @requires, base runtime (click) must be ensured.

        Regression: generated python workflow templates import click but do not
        declare it; a bare global venv has no click, so `mcli run -g <cmd>`
        crashed with ModuleNotFoundError: No module named 'click'. The empty
        @requires must NOT short-circuit before base deps are installed.
        """
        from mcli.lib.pyenv import PyEnvManager

        with tempfile.TemporaryDirectory() as tmpdir:
            workspace = Path(tmpdir)

            with patch.dict(os.environ, {"MCLI_USE_SYSTEM_PYTHON": "true"}):
                manager = PyEnvManager(workspace_dir=workspace)

                with (
                    patch.object(manager, "resolve_environment", return_value=(None, "system")),
                    patch.object(
                        manager, "get_python_executable", return_value=Path(sys.executable)
                    ),
                    patch("mcli.lib.pyenv.manager.DependencyChecker") as mock_checker_cls,
                    patch("sys.stdin") as mock_stdin,
                ):
                    mock_stdin.isatty.return_value = False
                    mock_checker = mock_checker_cls.return_value
                    mock_checker.merge_base_runtime.return_value = ["click"]
                    mock_checker.check_installed.return_value = ([], ["click"])
                    mock_checker.install_packages.return_value = None

                    result = manager.check_and_install_deps([], "test_script")

                    assert result is True
                    mock_checker.install_packages.assert_called_once()
                    installed_arg = mock_checker.install_packages.call_args[0][0]
                    assert "click" in installed_arg


def _system_python_non_tty(monkeypatch):
    """Use system Python and a non-TTY so install does not create a venv."""
    monkeypatch.setenv("MCLI_USE_SYSTEM_PYTHON", "true")
    monkeypatch.delenv("MCLI_VENV_PATH", raising=False)
    monkeypatch.delenv("MCLI_AUTO_INSTALL_DEPS", raising=False)
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)


def _record_missing_install(monkeypatch):
    """Record install_packages. Do not mock parse_requires or classification."""
    captured = {}

    def fake_check(self, packages):
        return [], list(packages)

    def fake_install(self, packages, venv_path):
        captured["packages"] = list(packages)
        return True

    monkeypatch.setattr(
        "mcli.lib.pyenv.manager.DependencyChecker.check_installed",
        fake_check,
    )
    monkeypatch.setattr(
        "mcli.lib.pyenv.manager.DependencyChecker.install_packages",
        fake_install,
    )
    return captured


class TestPythonLibraryPlan:
    """Python @requires reaches uv pip only when the plan says library."""

    def test_pip_prefix_installs_the_remainder(self, monkeypatch, tmp_path):
        """pip:requests is installed as requests, not as the prefixed token."""
        from mcli.lib.pyenv import PyEnvManager

        captured = _record_missing_install(monkeypatch)
        _system_python_non_tty(monkeypatch)
        manager = PyEnvManager(workspace_dir=tmp_path)

        assert manager.check_and_install_deps(["pip:requests"], "report") is True

        packages = captured["packages"]
        assert "requests" in packages
        assert "pip:requests" not in packages
        assert "click" in packages

    def test_unmanaged_tokens_are_absent_from_install(self, monkeypatch, tmp_path):
        """npm:, sys:, and prose are not installed. A bare name still is."""
        from mcli.lib.pyenv import PyEnvManager

        captured = _record_missing_install(monkeypatch)
        _system_python_non_tty(monkeypatch)
        manager = PyEnvManager(workspace_dir=tmp_path)
        requires = ["requests", "jq", "npm:webpack", "sys:ghostscript", "port number"]

        assert manager.check_and_install_deps(requires, "report") is True

        packages = captured["packages"]
        assert "requests" in packages
        assert "jq" in packages
        assert "npm:webpack" not in packages
        assert "sys:ghostscript" not in packages
        assert "port number" not in packages

    @pytest.mark.parametrize(
        "token",
        [
            "https://evil.example/pkg.whl",
            "nota:leftpad",
            "requests|curl",
        ],
    )
    def test_rejected_token_does_not_install_a_sibling(self, monkeypatch, tmp_path, token):
        """A URL, unknown prefix, or argv metacharacter blocks the whole install."""
        from mcli.lib.pyenv import PyEnvManager

        captured = _record_missing_install(monkeypatch)
        _system_python_non_tty(monkeypatch)
        manager = PyEnvManager(workspace_dir=tmp_path)

        result = manager.check_and_install_deps(["numpy", token], "report")

        assert result is False
        assert "packages" not in captured

    def test_spaced_version_spec_is_accepted(self, monkeypatch, tmp_path):
        """pandas >= 1.0 stays one spec. Prose beside it is not installed."""
        from mcli.lib.pyenv import PyEnvManager

        captured = _record_missing_install(monkeypatch)
        _system_python_non_tty(monkeypatch)
        manager = PyEnvManager(workspace_dir=tmp_path)
        spec = "pandas >= 1.0"

        assert manager.check_and_install_deps([spec, "port number"], "report") is True

        packages = captured["packages"]
        assert spec in packages
        assert "port number" not in packages

    def test_marker_is_absent_and_sibling_is_installed(self, monkeypatch, tmp_path):
        """A marker token is skipped. requests beside it is still installed."""
        from mcli.lib.pyenv import PyEnvManager

        captured = _record_missing_install(monkeypatch)
        _system_python_non_tty(monkeypatch)
        manager = PyEnvManager(workspace_dir=tmp_path)
        marker = "numpy; python_version < '3.0'"

        assert manager.check_and_install_deps(["requests", marker], "report") is True

        packages = captured["packages"]
        assert "requests" in packages
        assert marker not in packages
        assert all(";" not in package for package in packages)

    @pytest.mark.parametrize("switch", ["0", "false", "no"])
    def test_kill_switch_blocks_uv_on_non_tty(self, monkeypatch, tmp_path, switch):
        """MCLI_AUTO_INSTALL_DEPS off on a non-TTY returns False and does not call uv."""
        from mcli.lib.pyenv import PyEnvManager

        monkeypatch.setenv("MCLI_AUTO_INSTALL_DEPS", switch)
        monkeypatch.setenv("MCLI_USE_SYSTEM_PYTHON", "true")
        monkeypatch.delenv("MCLI_VENV_PATH", raising=False)
        monkeypatch.setattr("sys.stdin.isatty", lambda: False)

        def fake_run(cmd, **kwargs):
            raise AssertionError(cmd)

        monkeypatch.setattr("mcli.lib.pyenv.deps.subprocess.run", fake_run)
        monkeypatch.setattr("mcli.lib.pyenv.venv.subprocess.run", fake_run)
        manager = PyEnvManager(workspace_dir=tmp_path)

        assert manager.check_and_install_deps(["requests"], "report") is False

    def test_satisfied_library_returns_venv_bin(self, monkeypatch, tmp_path):
        """An already-installed library returns the venv bin and does not run uv pip."""
        from mcli.lib.pyenv import PyEnvManager

        venv = tmp_path / "venv"
        venv.mkdir()
        monkeypatch.setenv("MCLI_VENV_PATH", str(venv))
        monkeypatch.delenv("MCLI_USE_SYSTEM_PYTHON", raising=False)
        monkeypatch.delenv("MCLI_AUTO_INSTALL_DEPS", raising=False)
        monkeypatch.setattr("sys.stdin.isatty", lambda: False)

        def fake_check(self, packages):
            return list(packages), []

        def fake_install(self, packages, venv_path):
            raise AssertionError(packages)

        monkeypatch.setattr(
            "mcli.lib.pyenv.manager.DependencyChecker.check_installed",
            fake_check,
        )
        monkeypatch.setattr(
            "mcli.lib.pyenv.manager.DependencyChecker.install_packages",
            fake_install,
        )
        manager = PyEnvManager(workspace_dir=tmp_path)

        ok, bin_dir = manager.execute_library_items(["requests"], "report", seed_base=False)

        assert ok is True
        bin_name = "Scripts" if sys.platform == "win32" else "bin"
        assert bin_dir == str(venv / bin_name)

    def test_system_success_has_no_bin_and_decline_is_false(self, monkeypatch, tmp_path):
        """System Python success is (True, None). A declined install is (False, None)."""
        from mcli.lib.pyenv import PyEnvManager

        def fake_check(self, packages):
            return [], list(packages)

        def fake_install(self, packages, venv_path):
            return True

        monkeypatch.setattr(
            "mcli.lib.pyenv.manager.DependencyChecker.check_installed",
            fake_check,
        )
        monkeypatch.setattr(
            "mcli.lib.pyenv.manager.DependencyChecker.install_packages",
            fake_install,
        )
        monkeypatch.delenv("MCLI_AUTO_INSTALL_DEPS", raising=False)
        monkeypatch.setenv("MCLI_USE_SYSTEM_PYTHON", "true")
        monkeypatch.delenv("MCLI_VENV_PATH", raising=False)
        monkeypatch.setattr("sys.stdin.isatty", lambda: False)
        system = PyEnvManager(workspace_dir=tmp_path)

        ok, bin_dir = system.execute_library_items(["requests"], "report", seed_base=False)

        assert (ok, bin_dir) == (True, None)

        venv = tmp_path / "venv"
        venv.mkdir()
        monkeypatch.setenv("MCLI_VENV_PATH", str(venv))
        monkeypatch.delenv("MCLI_USE_SYSTEM_PYTHON", raising=False)
        monkeypatch.setattr("sys.stdin.isatty", lambda: True)
        seen = {}

        def decline(*args, **kwargs):
            seen.update(kwargs)
            return False

        monkeypatch.setattr("mcli.lib.pyenv.manager.click.confirm", decline)
        interactive = PyEnvManager(workspace_dir=tmp_path)

        ok, bin_dir = interactive.execute_library_items(["requests"], "report", seed_base=False)

        assert (ok, bin_dir) == (False, None)
        assert seen.get("default") is True

    @pytest.mark.parametrize("switch", ["0", "false", "no"])
    def test_off_switch_on_tty_defaults_confirm_to_no(self, monkeypatch, tmp_path, switch):
        """An off switch on a TTY prompts with default No. No does not install."""
        from mcli.lib.pyenv import PyEnvManager

        venv = tmp_path / "venv"
        venv.mkdir()
        monkeypatch.setenv("MCLI_VENV_PATH", str(venv))
        monkeypatch.delenv("MCLI_USE_SYSTEM_PYTHON", raising=False)
        monkeypatch.setenv("MCLI_AUTO_INSTALL_DEPS", switch)
        monkeypatch.setattr("sys.stdin.isatty", lambda: True)

        def fake_check(self, packages):
            return [], list(packages)

        def fake_install(self, packages, venv_path):
            raise AssertionError(packages)

        monkeypatch.setattr(
            "mcli.lib.pyenv.manager.DependencyChecker.check_installed",
            fake_check,
        )
        monkeypatch.setattr(
            "mcli.lib.pyenv.manager.DependencyChecker.install_packages",
            fake_install,
        )
        seen = {}

        def decline(*args, **kwargs):
            seen.update(kwargs)
            return False

        monkeypatch.setattr("mcli.lib.pyenv.manager.click.confirm", decline)
        manager = PyEnvManager(workspace_dir=tmp_path)

        ok, bin_dir = manager.execute_library_items(["requests"], "report", seed_base=False)

        assert (ok, bin_dir) == (False, None)
        assert seen.get("default") is False

    def test_seed_base_false_does_not_create_a_venv_for_click(self, monkeypatch, tmp_path):
        """Empty specs with seed_base False do not create a venv just to obtain click."""
        from mcli.lib.pyenv import PyEnvManager

        monkeypatch.delenv("MCLI_VENV_PATH", raising=False)
        monkeypatch.delenv("MCLI_USE_SYSTEM_PYTHON", raising=False)
        monkeypatch.delenv("MCLI_AUTO_INSTALL_DEPS", raising=False)
        monkeypatch.setenv("MCLI_HOME", str(tmp_path / "home"))
        manager = PyEnvManager(workspace_dir=tmp_path)

        def fail_create():
            raise AssertionError("venv")

        monkeypatch.setattr(manager.venv_manager, "ensure_global_venv", fail_create)

        ok, bin_dir = manager.execute_library_items([], "report", seed_base=False)

        assert (ok, bin_dir) == (True, None)

    def test_empty_specs_seed_click_and_return_no_bin(self, monkeypatch, tmp_path):
        """seed_base True with no specs installs click and does not return a bin."""
        from mcli.lib.pyenv import PyEnvManager

        captured = _record_missing_install(monkeypatch)
        venv = tmp_path / "venv"
        venv.mkdir()
        monkeypatch.setenv("MCLI_VENV_PATH", str(venv))
        monkeypatch.delenv("MCLI_USE_SYSTEM_PYTHON", raising=False)
        monkeypatch.delenv("MCLI_AUTO_INSTALL_DEPS", raising=False)
        monkeypatch.setattr("sys.stdin.isatty", lambda: False)
        manager = PyEnvManager(workspace_dir=tmp_path)

        ok, bin_dir = manager.execute_library_items([], "report", seed_base=True)

        assert (ok, bin_dir) == (True, None)
        assert captured["packages"] == ["click"]


def _python_workflow(directory: Path, name: str, requires: str, body: str) -> Path:
    """Write a Python workflow whose @requires line is the case under test."""
    path = directory / f"{name}.py"
    path.write_text(
        "#!/usr/bin/env python3\n"
        f"# @description: test {name}\n"
        f"# @requires: {requires}\n"
        f"{body}\n"
    )
    return path


def _invoke_workflow(workflows: Path, script: Path):
    """Load the workflow the way mcli does and invoke it once."""
    import click
    from click.testing import CliRunner

    from mcli.lib.script_loader import ScriptLoader

    command = ScriptLoader(workflows).load_command(script)
    assert command is not None

    @click.group()
    def cli():
        pass

    cli.add_command(command)
    return CliRunner().invoke(cli, [script.stem])


def _quiet_python_env(monkeypatch):
    """Use system Python and allow an install without a prompt."""
    monkeypatch.setenv("MCLI_USE_SYSTEM_PYTHON", "true")
    monkeypatch.setenv("MCLI_AUTO_INSTALL_DEPS", "1")
    monkeypatch.delenv("MCLI_VENV_PATH", raising=False)
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)
    monkeypatch.setattr("sys.stdout.isatty", lambda: False)


def _record_uv(monkeypatch, tool_result=0):
    """Record uv commands. A workflow script still runs with the real subprocess."""
    import subprocess

    tool_calls = []
    pip_calls = []
    real_run = subprocess.run

    def fake_run(cmd, **kwargs):
        argv = list(cmd)
        if argv[:3] == ["uv", "tool", "install"]:
            tool_calls.append(argv)
            return subprocess.CompletedProcess(argv, tool_result, "", "no such package")
        if argv[:4] == ["uv", "tool", "dir", "--bin"]:
            tool_calls.append(argv)
            return subprocess.CompletedProcess(argv, 0, "/opt/uv-bin\n", "")
        if argv[:3] == ["uv", "pip", "list"]:
            pip_calls.append(argv)
            return subprocess.CompletedProcess(argv, 0, "click==8.1.7\n", "")
        if argv[:3] == ["uv", "pip", "install"]:
            pip_calls.append(argv)
            return subprocess.CompletedProcess(argv, 0, "", "")
        if argv and argv[0] == "uv":
            raise AssertionError(argv)
        return real_run(argv, **kwargs)

    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setattr(
        "mcli.lib.pyenv.shell_tools.shutil.which",
        lambda name, path=None: None,
    )
    return tool_calls, pip_calls


def _legacy_dep_calls(monkeypatch):
    """Record check_and_install_deps. The loader must not use it for tools."""
    from mcli.lib.pyenv.manager import PyEnvManager

    calls = []
    original = PyEnvManager.check_and_install_deps

    def spy(self, requires, script_name, auto_install=False):
        calls.append(list(requires))
        return original(self, requires, script_name, auto_install=auto_install)

    monkeypatch.setattr(PyEnvManager, "check_and_install_deps", spy)
    return calls


class TestPythonWorkflowTools:
    """A Python workflow installs tool: tokens and does not install a rejection."""

    def setup_method(self):
        """Create an empty workflow directory."""
        self.workflows = Path(tempfile.mkdtemp()) / "workflows"
        self.workflows.mkdir()
        self.marker = self.workflows / "ran.txt"

    def teardown_method(self):
        """Remove the workflow directory."""
        import shutil

        shutil.rmtree(self.workflows.parent, ignore_errors=True)

    def _ran_body(self) -> str:
        return "from pathlib import Path\n" f"Path({str(self.marker)!r}).write_text('ran')\n"

    def test_rejected_sibling_does_not_call_uv_tool_install(self, monkeypatch):
        """A rejected token blocks uv tool install, including a tool: sibling."""
        _quiet_python_env(monkeypatch)
        tool_calls, pip_calls = _record_uv(monkeypatch)
        legacy = _legacy_dep_calls(monkeypatch)
        script = _python_workflow(
            self.workflows,
            "report",
            "tool:gallery-dl, nota:leftpad",
            self._ran_body(),
        )

        result = _invoke_workflow(self.workflows, script)

        assert result.exit_code != 0
        assert tool_calls == []
        assert pip_calls == []
        assert legacy == []
        assert not self.marker.exists()

    def test_failed_tool_install_does_not_call_uv_pip_install(self, monkeypatch):
        """uv tool install failure exits before uv pip install and the script."""
        _quiet_python_env(monkeypatch)
        tool_calls, pip_calls = _record_uv(monkeypatch, tool_result=1)
        script = _python_workflow(
            self.workflows,
            "report",
            "tool:gallery-dl",
            self._ran_body(),
        )

        result = _invoke_workflow(self.workflows, script)
        pip_installs = [cmd for cmd in pip_calls if cmd[:3] == ["uv", "pip", "install"]]

        assert result.exit_code != 0
        assert tool_calls == [["uv", "tool", "install", "gallery-dl"]]
        assert pip_installs == []
        assert not self.marker.exists()

    def test_bare_gallery_dl_is_not_passed_to_uv_tool_install(self, monkeypatch):
        """gallery-dl on a Python command is a library spec, not uv tool install."""
        _quiet_python_env(monkeypatch)
        tool_calls, pip_calls = _record_uv(monkeypatch)
        legacy = _legacy_dep_calls(monkeypatch)
        script = _python_workflow(
            self.workflows,
            "report",
            "gallery-dl",
            self._ran_body(),
        )

        result = _invoke_workflow(self.workflows, script)
        tool_installs = [cmd for cmd in tool_calls if cmd[:3] == ["uv", "tool", "install"]]
        pip_installs = [cmd for cmd in pip_calls if cmd[:3] == ["uv", "pip", "install"]]

        assert result.exit_code == 0
        assert tool_installs == []
        assert legacy == []
        assert any("gallery-dl" in cmd for cmd in pip_installs)
        assert self.marker.exists()

    def test_installed_tool_bin_is_prepended_for_the_script(self, monkeypatch):
        """The uv tool bin is the first PATH entry when the script runs."""
        _quiet_python_env(monkeypatch)
        tool_calls, _pip_calls = _record_uv(monkeypatch)
        script = _python_workflow(
            self.workflows,
            "report",
            "tool:gallery-dl",
            "import os\nprint(os.environ['PATH'])\n",
        )

        result = _invoke_workflow(self.workflows, script)

        assert tool_calls[0] == ["uv", "tool", "install", "gallery-dl"]
        assert result.exit_code == 0
        path_line = next(line for line in result.output.splitlines() if "/opt/uv-bin" in line)
        assert path_line.split(os.pathsep)[0] == "/opt/uv-bin"


class TestExecuteInVenvPrependPath:
    """prepend_path is in front of the venv bin and a caller PATH is ignored."""

    def test_prepend_path_puts_tool_bin_before_the_venv_bin(self, monkeypatch, tmp_path):
        """PATH is tool bin, then venv bin, then the original PATH."""
        from mcli.lib.pyenv import PyEnvManager

        venv = tmp_path / "venv"
        bin_name = "Scripts" if sys.platform == "win32" else "bin"
        bin_dir = venv / bin_name
        bin_dir.mkdir(parents=True)
        monkeypatch.setenv("MCLI_VENV_PATH", str(venv))
        monkeypatch.setenv("PATH", "/usr/bin")
        monkeypatch.delenv("MCLI_USE_SYSTEM_PYTHON", raising=False)
        monkeypatch.setattr("sys.stdout.isatty", lambda: False)
        seen = {}

        def fake_run(cmd, env=None, **kwargs):
            import subprocess

            seen["env"] = dict(env or {})
            return subprocess.CompletedProcess(cmd, 0, "", "")

        monkeypatch.setattr("mcli.lib.pyenv.manager.subprocess.run", fake_run)
        script = tmp_path / "job.py"
        script.write_text("print('ok')\n")
        manager = PyEnvManager(workspace_dir=tmp_path)

        manager.execute_in_venv(
            script,
            [],
            env={"MCLI_COMMAND": "job", "PATH": "/evil"},
            prepend_path="/opt/uv-bin",
        )

        parts = seen["env"]["PATH"].split(os.pathsep)
        assert parts[0] == "/opt/uv-bin"
        assert parts[1] == str(bin_dir)
        assert "/usr/bin" in parts
        assert "/evil" not in parts
        assert seen["env"]["MCLI_COMMAND"] == "job"
        assert seen["env"]["VIRTUAL_ENV"] == str(venv)


class TestPyEnvIntegration:
    """Integration tests for pyenv module."""

    def test_imports_work(self):
        """Test that all public imports work."""
        from mcli.lib.pyenv import DependencyChecker, PyEnvManager, VenvManager

        assert PyEnvManager is not None
        assert VenvManager is not None
        assert DependencyChecker is not None

    def test_constants_available(self):
        """Test that related constants are available."""
        from mcli.lib.constants import EnvVars, VenvMessages, VenvPaths

        assert hasattr(EnvVars, "MCLI_AUTO_INSTALL_DEPS")
        assert hasattr(EnvVars, "MCLI_USE_SYSTEM_PYTHON")
        assert hasattr(EnvVars, "MCLI_VENV_PATH")
        assert hasattr(VenvPaths, "LOCAL_VENV_NAMES")
        assert hasattr(VenvMessages, "MISSING_DEPS")


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
