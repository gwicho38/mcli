"""Python environment manager for mcli workflows.

This module provides the main orchestrator for Python environment management,
including environment detection, dependency checking, and script execution.
"""

import os
import subprocess  # nosec B404
import sys
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import click

from mcli.lib.constants import EnvVars, VenvMessages, VenvPaths
from mcli.lib.logger import get_logger

from .deps import DependencyChecker
from .requires import (
    REASON_BAD_SPEC,
    REASON_FOREIGN,
    REASON_MARKER,
    REASON_PROSE,
    REASON_UNKNOWN_PREFIX,
    REASON_UNSAFE,
    build_bootstrap_plan,
)
from .venv import VenvManager

logger = get_logger(__name__)

AUTO_INSTALL_OFF = frozenset({"0", "false", "no"})
AUTO_INSTALL_ON = frozenset({"true", "1", "yes"})
_PLAN_WARNINGS = {
    REASON_PROSE: VenvMessages.IGNORED_PROSE,
    REASON_FOREIGN: VenvMessages.FOREIGN_PREFIX_IGNORED,
    REASON_MARKER: VenvMessages.IGNORED_MARKER,
}
_REJECT_TEXT = {
    REASON_UNSAFE: VenvMessages.REJECT_REASON_UNSAFE,
    REASON_BAD_SPEC: VenvMessages.REJECT_REASON_BAD_SPEC,
    REASON_UNKNOWN_PREFIX: VenvMessages.REJECT_REASON_UNKNOWN_PREFIX,
}


class PyEnvManager:
    """Manages Python environments for workflow execution.

    This class orchestrates:
    - Detection of local vs global virtual environments
    - Dependency checking and installation
    - Script execution in the appropriate environment
    """

    def __init__(self, workspace_dir: Optional[Path] = None) -> None:
        """Initialize the environment manager.

        Args:
            workspace_dir: Optional workspace directory for local venv detection.
                          Defaults to current working directory.
        """
        self.workspace_dir = workspace_dir or Path.cwd()
        self.venv_manager = VenvManager()
        self._resolved_venv: Optional[Path] = None
        self._resolved_source: Optional[str] = None

    def resolve_environment(self) -> tuple[Optional[Path], str]:
        """Resolve which virtual environment to use.

        Resolution order:
        1. MCLI_VENV_PATH environment variable (explicit override)
        2. MCLI_USE_SYSTEM_PYTHON env var (skip venv detection)
        3. Local venv (.venv or venv in workspace)
        4. Global MCLI venv (~/.mcli/venv/)

        Returns:
            Tuple of (venv_path, source) where source is one of:
            'override', 'system', 'local', 'global'
        """
        if self._resolved_venv is not None:
            return self._resolved_venv, self._resolved_source or "cached"

        # Check for explicit override
        override_path = os.getenv(EnvVars.MCLI_VENV_PATH)
        if override_path:
            venv_path = Path(override_path)
            if venv_path.is_dir():
                self._resolved_venv = venv_path
                self._resolved_source = "override"
                logger.debug(VenvMessages.USING_OVERRIDE_VENV.format(path=venv_path))
                return venv_path, "override"

        # Check if user wants system Python
        if os.getenv(EnvVars.MCLI_USE_SYSTEM_PYTHON, "").lower() in ("true", "1", "yes"):
            self._resolved_venv = None
            self._resolved_source = "system"
            logger.debug(VenvMessages.USING_SYSTEM_PYTHON_ENV_SET)
            return None, "system"

        # Try to find local venv
        local_venv = self.venv_manager.find_local_venv(self.workspace_dir)
        if local_venv:
            self._resolved_venv = local_venv
            self._resolved_source = "local"
            logger.debug(VenvMessages.USING_LOCAL_VENV.format(path=local_venv))
            return local_venv, "local"

        # Fall back to global venv
        global_venv = self.venv_manager.get_global_venv_path()
        self._resolved_venv = global_venv
        self._resolved_source = "global"
        logger.debug(VenvMessages.USING_GLOBAL_VENV.format(path=global_venv))
        return global_venv, "global"

    def get_python_executable(self) -> Path:
        """Get the Python executable for the resolved environment.

        Returns:
            Path to the Python executable.
        """
        venv_path, source = self.resolve_environment()

        if source == "system" or venv_path is None:
            return Path(sys.executable)

        return self.venv_manager.get_python_from_venv(venv_path)

    def check_and_install_deps(
        self,
        requires: list[str],
        script_name: str,
        auto_install: bool = False,
    ) -> bool:
        """Install Python library specs from the bootstrap plan.

        A rejected token returns False and does not install a sibling.
        Tools are not installed here.

        Args:
            requires: List of required packages from @requires metadata.
            script_name: Name of the script (for display).
            auto_install: If True, install without prompting.

        Returns:
            True if library dependencies are satisfied or installed.
        """
        plan = build_bootstrap_plan(requires, command_name=script_name, language="python")
        for item in plan.items:
            logger.debug(
                VenvMessages.CLASSIFIED_REQUIREMENT.format(
                    token=item.token,
                    action=item.action.value,
                    reason=item.reason,
                    command=script_name,
                    language="python",
                )
            )
            template = _PLAN_WARNINGS.get(item.reason)
            if template is not None:
                logger.warning(template.format(token=item.token))
        for token in plan.warnings:
            logger.warning(VenvMessages.DROPPED_REQUIREMENT.format(token=token))
        if plan.rejected:
            for item in plan.rejected:
                reason = _REJECT_TEXT.get(item.reason, item.reason)
                click.echo(
                    VenvMessages.REQUIREMENT_REJECTED.format(token=item.token, reason=reason),
                    err=True,
                )
            return False
        specs = [item.spec for item in plan.libraries if item.spec]
        ok, _ = self.execute_library_items(
            specs,
            script_name,
            seed_base=True,
            auto_install=auto_install,
        )
        return ok

    def execute_library_items(
        self,
        specs: list[str],
        script_name: str,
        *,
        seed_base: bool,
        auto_install: bool = False,
    ) -> tuple[bool, str | None]:
        """Install library specs with uv pip and return the venv bin.

        ``seed_base`` merges the framework runtime. It does not merge click
        when False, and an empty spec list then does not create a venv.
        The bin uses the same Scripts-or-bin rule as ``get_venv_env_vars``.
        It is None for system Python and for an empty spec list. A decline
        or a failed install returns False and no bin.

        Args:
            specs: Library package specs. Prefixes are already removed.
            script_name: Name of the script (for display).
            seed_base: When True, merge the base runtime packages.
            auto_install: When True, install without prompting.

        Returns:
            Success flag, and the venv bin when specs are non-empty and the
            source is not system Python.
        """
        spec_list = [spec for spec in specs if spec]
        if not spec_list and not seed_base:
            return True, None

        # Settings.mcli_auto_install_deps defaults to false and is not this switch.
        # Off on a non-TTY must not call uv. Listing packages also calls uv.
        raw = os.getenv(EnvVars.MCLI_AUTO_INSTALL_DEPS)
        switch = "" if raw is None else raw.strip().lower()
        if not auto_install and switch in AUTO_INSTALL_OFF and not sys.stdin.isatty():
            logger.info(VenvMessages.AUTO_INSTALL_DISABLED)
            return False, None

        venv_path, source = self.resolve_environment()
        if source == "global" and venv_path:
            venv_path = self.venv_manager.ensure_global_venv()

        python_exe = self.get_python_executable()
        checker = DependencyChecker(python_exe)
        packages = list(spec_list)
        if seed_base:
            # click is assumed by generated Python workflows, even with no @requires.
            packages = checker.merge_base_runtime(packages, VenvPaths.BASE_RUNTIME_PACKAGES)

        if not packages:
            logger.debug(VenvMessages.NO_DEPS_SPECIFIED)
            return True, None

        logger.debug(VenvMessages.CHECKING_DEPS.format(script=script_name))
        _, missing = checker.check_installed(packages)
        bin_dir = None
        if spec_list and source != "system" and venv_path is not None:
            path_value = self.venv_manager.get_venv_env_vars(venv_path).get("PATH", "")
            if path_value:
                bin_dir = path_value.split(os.pathsep)[0]

        if not missing:
            logger.debug(VenvMessages.DEPS_SATISFIED)
            return True, bin_dir

        missing_str = ", ".join(missing)
        click.echo(VenvMessages.MISSING_DEPS.format(packages=missing_str))

        if auto_install or switch in AUTO_INSTALL_ON:
            should_install = True
        elif not sys.stdin.isatty():
            logger.info(VenvMessages.NON_INTERACTIVE_AUTO_INSTALL)
            should_install = True
        else:
            venv_display = str(venv_path) if venv_path else "system"
            prompt_msg = VenvMessages.PROMPT_INSTALL_DEPS.format(
                venv=venv_display,
                packages=missing_str,
            )
            prompt_default = switch not in AUTO_INSTALL_OFF
            should_install = click.confirm(prompt_msg, default=prompt_default)

        if not should_install:
            return False, None
        try:
            checker.install_packages(missing, venv_path)
        except RuntimeError as exc:
            click.echo(str(exc), err=True)
            return False, None
        return True, bin_dir

    def execute_in_venv(
        self,
        script_path: Path,
        args: list[str],
        env: Optional[dict[str, str]] = None,
        prepend_path: str | None = None,
    ) -> subprocess.CompletedProcess:
        """Execute a Python script in the resolved virtual environment.

        When running in a TTY, stdio is inherited so interactive/TUI apps
        (e.g. Textual, curses) work correctly. Otherwise output is captured.

        Args:
            script_path: Path to the Python script.
            args: Command line arguments for the script.
            env: Additional environment variables. PATH is not applied.
            prepend_path: Directory placed in front of the venv bin on PATH.

        Returns:
            CompletedProcess with the execution results.
        """
        venv_path, source = self.resolve_environment()

        # Build execution environment
        if venv_path and source != "system":
            exec_env = self.venv_manager.get_venv_env_vars(venv_path)
        else:
            exec_env = os.environ.copy()

        if prepend_path:
            current = exec_env.get("PATH", "")
            prefix = f"{prepend_path}{os.pathsep}{current}" if current else prepend_path
            exec_env["PATH"] = prefix

        # PATH in env would replace the venv bin. Drop it.
        if env:
            exec_env.update({key: value for key, value in env.items() if key != "PATH"})

        python_exe = self.get_python_executable()
        cmd = [str(python_exe), str(script_path)] + args

        if sys.stdout.isatty():
            # Interactive: inherit stdio so TUI frameworks work
            return subprocess.run(cmd, env=exec_env)  # nosec B603
        else:
            # Non-interactive: capture output for piping
            return subprocess.run(  # nosec B603
                cmd,
                env=exec_env,
                capture_output=True,
                text=True,
            )

    def get_status(self) -> dict[str, str]:
        """Get the current environment status for display.

        Returns:
            Dictionary with status information.
        """
        venv_path, source = self.resolve_environment()

        status = {
            "source": source,
            "python": str(self.get_python_executable()),
        }

        if venv_path:
            status["venv_path"] = str(venv_path)
            status["venv_exists"] = str(venv_path.exists())

        return status
