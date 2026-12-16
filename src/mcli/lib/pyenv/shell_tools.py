"""Install the CLI a shell workflow is named for.

Shell ``@requires`` holds three kinds of text: a Python CLI (``gallery-dl``),
a system program (``ghostscript``), and prose (``port number``). This module
installs only the Python CLI whose name is the command name.

``uv tool install`` puts a Python CLI on PATH. That is the documented uv
tool flow: https://docs.astral.sh/uv/concepts/tools/
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from collections.abc import Mapping
from pathlib import Path

import click

from mcli.lib.constants import VenvMessages

_PACKAGE_TOKEN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
PEP503_SEPARATOR = "[-_.]+"
_TOOL_INSTALL_TIMEOUT_SECONDS = 300
_TOOL_DIR_TIMEOUT_SECONDS = 30


class ToolInstallError(RuntimeError):
    """``uv tool install`` did not put the command on PATH."""


def normalize_cli_name(name: str) -> str:
    """PEP 503 name, so ``gallery_dl`` and ``gallery-dl`` compare equal."""
    return re.sub(PEP503_SEPARATOR, "-", name).lower()


def requirement_tokens(requires: list[str] | None) -> list[str]:
    """Split ``@requires`` values on commas. Keep each token's own text."""
    if not requires:
        return []
    tokens: list[str] = []
    for req in requires:
        for part in str(req).split(","):
            part = part.strip()
            if part:
                tokens.append(part)
    return tokens


def matching_cli_requirement(command_name: str, requires: list[str] | None) -> str | None:
    """Return the requirement that names this command, when it is a package token."""
    want = normalize_cli_name(command_name)
    for token in requirement_tokens(requires):
        if _PACKAGE_TOKEN.fullmatch(token) and normalize_cli_name(token) == want:
            return token
    return None


def prepare_shell_environment(
    command_name: str,
    requires: list[str] | None,
    env: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Copy ``env`` and install this command's CLI when it is not on PATH.

    A missing system tool or a prose requirement is left unchanged. The shell
    script keeps its own check for those.
    """
    base = dict(os.environ if env is None else env)
    package = matching_cli_requirement(command_name, requires)
    if package is None or shutil.which(package, path=base.get("PATH")):
        return base

    click.echo(VenvMessages.INSTALLING_CLI.format(package=package))
    return _install_cli(package, base)


def _install_cli(package: str, env: Mapping[str, str]) -> dict[str, str]:
    try:
        result = subprocess.run(
            ["uv", "tool", "install", package],
            capture_output=True,
            text=True,
            timeout=_TOOL_INSTALL_TIMEOUT_SECONDS,
        )
    except FileNotFoundError as exc:
        raise ToolInstallError(VenvMessages.UV_NOT_INSTALLED) from exc
    except subprocess.TimeoutExpired as exc:
        raise ToolInstallError(
            VenvMessages.CLI_INSTALL_FAILED.format(
                package=package, error=VenvMessages.CLI_INSTALL_TIMED_OUT
            )
        ) from exc

    if result.returncode != 0:
        detail = (result.stderr or result.stdout or VenvMessages.CLI_INSTALL_NO_OUTPUT).strip()
        raise ToolInstallError(
            VenvMessages.CLI_INSTALL_FAILED.format(package=package, error=detail)
        )

    updated = dict(env)
    bin_dir = _tool_bin_dir()
    path = updated.get("PATH", "")
    updated["PATH"] = f"{bin_dir}{os.pathsep}{path}" if path else bin_dir
    if shutil.which(package, path=updated["PATH"]) is None:
        raise ToolInstallError(
            VenvMessages.CLI_INSTALL_FAILED.format(
                package=package,
                error=VenvMessages.CLI_NOT_ON_PATH.format(package=package),
            )
        )
    return updated


def _tool_bin_dir() -> str:
    try:
        result = subprocess.run(
            ["uv", "tool", "dir", "--bin"],
            capture_output=True,
            text=True,
            timeout=_TOOL_DIR_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.TimeoutExpired):
        return str(Path.home() / ".local" / "bin")
    if result.returncode == 0 and result.stdout.strip():
        return result.stdout.strip()
    return str(Path.home() / ".local" / "bin")
