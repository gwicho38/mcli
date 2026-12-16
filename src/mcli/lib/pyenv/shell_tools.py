"""Install shell-workflow CLIs and pip libraries from the requirement plan.

``uv tool install`` puts a Python CLI on PATH. That is the documented uv
tool flow: https://docs.astral.sh/uv/concepts/tools/
A ``pip:`` token installs into the workflow venv.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path

import click

from mcli.lib.constants import EnvVars, VenvMessages
from mcli.lib.logger import get_logger
from mcli.lib.pyenv.manager import PyEnvManager
from mcli.lib.pyenv.requires import (
    REASON_BAD_SPEC,
    REASON_FOREIGN,
    REASON_MARKER,
    REASON_PROSE,
    REASON_UNKNOWN_PREFIX,
    REASON_UNSAFE,
    BootstrapPlan,
    ClassifiedRequirement,
    build_bootstrap_plan,
    normalize_package_name,
    spec_is_pinned,
)

logger = get_logger(__name__)

UV_TOOL_INSTALL = ("uv", "tool", "install")
UV_TOOL_DIR = ("uv", "tool", "dir", "--bin")
FALLBACK_BIN_PARTS = (".local", "bin")
AUTO_INSTALL_OFF = frozenset({"0", "false", "no"})
TOOL_INSTALL_TIMEOUT_SECONDS = 300
TOOL_DIR_TIMEOUT_SECONDS = 30
WARNING_BY_REASON = {
    REASON_PROSE: VenvMessages.IGNORED_PROSE,
    REASON_FOREIGN: VenvMessages.FOREIGN_PREFIX_IGNORED,
    REASON_MARKER: VenvMessages.IGNORED_MARKER,
}
REJECT_REASON_TEXT = {
    REASON_UNSAFE: VenvMessages.REJECT_REASON_UNSAFE,
    REASON_BAD_SPEC: VenvMessages.REJECT_REASON_BAD_SPEC,
    REASON_UNKNOWN_PREFIX: VenvMessages.REJECT_REASON_UNKNOWN_PREFIX,
}


class ToolInstallError(RuntimeError):
    """A tool install did not finish, so the script must not run."""


def prepare_shell_environment(
    command_name: str,
    requires: list[str] | None,
    env: Mapping[str, str] | None = None,
    *,
    workspace_dir: Path | None = None,
) -> dict[str, str]:
    """Copy ``env`` and install TOOL and LIBRARY items from a shell plan.

    A rejected token raises before uv. A tool failure raises before any
    library install. Library specs go to the workflow venv with
    ``seed_base`` false, so click is not merged. ``(False, None)`` raises
    and the script does not start.
    """
    base = dict(os.environ if env is None else env)
    plan = build_bootstrap_plan(requires, command_name=command_name, language="shell")
    _log_plan(plan, command_name)
    if plan.rejected:
        raise ToolInstallError(_rejected_message(plan))
    updated, tool_bin = execute_tool_items(plan.tools, base)
    specs = [item.spec for item in plan.libraries if item.spec]
    venv_bin = None
    if specs:
        ok, venv_bin = PyEnvManager(workspace_dir=workspace_dir).execute_library_items(
            specs,
            command_name,
            seed_base=False,
        )
        if not ok:
            raise ToolInstallError(VenvMessages.LIBRARY_NOT_INSTALLED)
    return prepend_bootstrap_path(updated, tool_bin=tool_bin, venv_bin=venv_bin)


def execute_tool_items(
    items: Sequence[ClassifiedRequirement],
    env: Mapping[str, str],
) -> tuple[dict[str, str], str | None]:
    """Install tool specs that this call must pass to ``uv tool install``.

    The returned bin is None only when this call did not run uv. An
    unpinned spec skips uv when ``which`` finds the distribution name or
    its hyphen form. A pinned spec always calls uv. Exit 0 is success.
    The caller prepends the bin. This function does not.
    """
    base = dict(env)
    pending = [item for item in items if item.spec and _needs_install(item, base)]
    if not pending:
        return base, None
    _refuse_when_auto_install_is_off()
    for item in pending:
        click.echo(VenvMessages.INSTALLING_CLI.format(package=item.spec))
        _run_tool_install(item.spec or "")
    return base, _tool_bin_dir()


def prepend_bootstrap_path(
    env: Mapping[str, str],
    *,
    tool_bin: str | None,
    venv_bin: str | None,
) -> dict[str, str]:
    """Put the tool bin, then the venv bin, in front of PATH.

    Skip a segment only when it is None. Keep a venv bin when this run
    did not call uv.
    """
    updated = dict(env)
    segments = [segment for segment in (tool_bin, venv_bin) if segment is not None]
    if not segments:
        return updated
    path = updated.get("PATH", "")
    prefix = os.pathsep.join(segments)
    updated["PATH"] = f"{prefix}{os.pathsep}{path}" if path else prefix
    return updated


def _needs_install(item: ClassifiedRequirement, env: Mapping[str, str]) -> bool:
    spec = item.spec or ""
    if spec_is_pinned(spec):
        return True
    return not _on_path(item.name or spec, env.get("PATH"))


def _on_path(name: str, path: str | None) -> bool:
    hyphen = normalize_package_name(name)
    checked: list[str] = []
    for candidate in (name, hyphen):
        if not candidate or candidate in checked:
            continue
        checked.append(candidate)
        if shutil.which(candidate, path=path):
            return True
    return False


def _refuse_when_auto_install_is_off() -> None:
    # Settings.mcli_auto_install_deps defaults to false and is not this switch.
    raw = os.getenv(EnvVars.MCLI_AUTO_INSTALL_DEPS)
    if raw is None or raw.strip().lower() not in AUTO_INSTALL_OFF:
        return
    if sys.stdin.isatty() and click.confirm(VenvMessages.PROMPT_INSTALL_TOOLS, default=False):
        return
    raise ToolInstallError(VenvMessages.AUTO_INSTALL_DISABLED)


def _run_tool_install(spec: str) -> None:
    try:
        result = subprocess.run(
            [*UV_TOOL_INSTALL, spec],
            capture_output=True,
            text=True,
            timeout=TOOL_INSTALL_TIMEOUT_SECONDS,
        )
    except FileNotFoundError as exc:
        raise ToolInstallError(VenvMessages.UV_NOT_INSTALLED) from exc
    except subprocess.TimeoutExpired as exc:
        raise ToolInstallError(
            VenvMessages.CLI_INSTALL_FAILED.format(
                package=spec,
                error=VenvMessages.CLI_INSTALL_TIMED_OUT,
            )
        ) from exc

    if result.returncode != 0:
        detail = (result.stderr or result.stdout or VenvMessages.CLI_INSTALL_NO_OUTPUT).strip()
        raise ToolInstallError(VenvMessages.CLI_INSTALL_FAILED.format(package=spec, error=detail))


def _tool_bin_dir() -> str:
    try:
        result = subprocess.run(
            list(UV_TOOL_DIR),
            capture_output=True,
            text=True,
            timeout=TOOL_DIR_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.TimeoutExpired):
        return _fallback_tool_bin()
    if result.returncode == 0 and result.stdout.strip():
        return result.stdout.strip()
    return _fallback_tool_bin()


def _fallback_tool_bin() -> str:
    return str(Path.home().joinpath(*FALLBACK_BIN_PARTS))


def _log_plan(plan: BootstrapPlan, command_name: str) -> None:
    for item in plan.items:
        logger.debug(
            VenvMessages.CLASSIFIED_REQUIREMENT.format(
                token=item.token,
                action=item.action.value,
                reason=item.reason,
                command=command_name,
                language="shell",
            )
        )
        template = WARNING_BY_REASON.get(item.reason)
        if template is not None:
            logger.warning(template.format(token=item.token))
    for token in plan.warnings:
        logger.warning(VenvMessages.DROPPED_REQUIREMENT.format(token=token))


def _rejected_message(plan: BootstrapPlan) -> str:
    lines = []
    for item in plan.rejected:
        reason = REJECT_REASON_TEXT.get(item.reason, item.reason)
        lines.append(VenvMessages.REQUIREMENT_REJECTED.format(token=item.token, reason=reason))
    return "\n".join(lines)
