"""
Native script loading for mcli workflows.

Loads and executes script files directly without JSON intermediate layer.
Supports Python (.py), Shell (.sh, .bash), JavaScript (.js), TypeScript (.ts),
and Jupyter notebooks (.ipynb).

Example:
    >>> from mcli.lib.script_loader import ScriptLoader
    >>> loader = ScriptLoader(Path("~/.mcli/workflows"))
    >>> loader.register_all_commands(app)  # Register with Click group
"""

import hashlib
import importlib.util
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Optional

import click

from mcli.lib import file_lock
from mcli.lib.constants import FileNames, Shells
from mcli.lib.logger.logger import get_logger, register_subprocess
from mcli.lib.pyenv import PyEnvManager
from mcli.lib.pyenv.shell_tools import ToolInstallError, prepare_shell_environment

logger = get_logger(__name__)


# Supported script extensions and their language mappings
SUPPORTED_EXTENSIONS: dict[str, str] = {
    ".py": "python",
    ".sh": "shell",
    ".bash": "shell",
    ".js": "javascript",
    ".ts": "typescript",
    ".ipynb": "ipynb",
}

# Maps user-facing suffixes to canonical language names
LANGUAGE_SUFFIXES: dict[str, str] = {
    "py": "python",
    "python": "python",
    "sh": "shell",
    "shell": "shell",
    "bash": "shell",
    "js": "javascript",
    "javascript": "javascript",
    "ts": "typescript",
    "typescript": "typescript",
    "ipynb": "ipynb",
}

# Reverse map: canonical language name → short suffix for display
LANGUAGE_TO_SUFFIX: dict[str, str] = {
    "python": "py",
    "shell": "sh",
    "javascript": "js",
    "typescript": "ts",
    "ipynb": "ipynb",
}

VOLATILE_COMMAND_FIELDS = frozenset({"last_modified"})
LOCKFILE_SCHEMA_VERSION = "2.0"


def parse_command_name(cmd_name: str) -> tuple[str, Optional[str]]:
    """Parse 'name:suffix' into (base_name, language_or_None).

    Uses rsplit so that names containing colons still work correctly.
    Unknown suffixes are treated as part of the base name (no language filter).

    Examples:
        >>> parse_command_name("backup:py")
        ("backup", "python")
        >>> parse_command_name("backup")
        ("backup", None)
        >>> parse_command_name("my:cmd:sh")
        ("my:cmd", "shell")
        >>> parse_command_name("backup:xyz")
        ("backup:xyz", None)
    """
    if ":" in cmd_name:
        base, suffix = cmd_name.rsplit(":", 1)
        language = LANGUAGE_SUFFIXES.get(suffix.lower())
        if language:
            return base, language
    return cmd_name, None


# Shebang patterns for language detection
SHEBANG_PATTERNS: dict[str, re.Pattern] = {
    "python": re.compile(r"#!/.*python"),
    "shell": re.compile(r"#!/.*(?:bash|sh|zsh|fish)"),
    "javascript": re.compile(r"#!/.*(?:node|bun)"),
    "typescript": re.compile(r"#!/.*(?:ts-node|deno|bun)"),
}

# Comment prefixes by language
COMMENT_PREFIX: dict[str, str] = {
    "python": "#",
    "shell": "#",
    "javascript": "//",
    "typescript": "//",
}

# Default metadata values
DEFAULT_METADATA: dict[str, Any] = {
    "description": "",
    "version": "1.0.0",
    "author": "",
    "group": "workflows",
    "requires": [],
    "tags": [],
    "shell": "bash",
}


def _shell_script_argv(script_path: Path, metadata: dict[str, Any]) -> list[str]:
    """Return the argv prefix that runs a shell workflow script.

    POSIX kernels honor the shebang, so the script runs directly. Windows
    cannot execute a shebang script (WinError 193), so the script is passed
    to an allowlisted interpreter (metadata ``shell``, default ``bash``).
    The lookup ignores the current directory so a planted ``bash.exe``
    cannot run.
    """
    if sys.platform != "win32":
        return [str(script_path)]
    name = metadata.get("shell") or Shells.DEFAULT
    if name not in Shells.WINDOWS_ALLOWED:
        raise ValueError(Shells.SHELL_NOT_ALLOWED.format(name=name, allowed=Shells.WINDOWS_ALLOWED))
    cwd = Path.cwd().resolve()
    entries = [
        e
        for e in os.environ.get("PATH", "").split(os.pathsep)
        if e.strip() not in ("", ".") and Path(e).is_absolute() and Path(e).resolve() != cwd
    ]
    previous = os.environ.get(Shells.NO_CWD_EXE_LOOKUP_VAR)
    os.environ[Shells.NO_CWD_EXE_LOOKUP_VAR] = "1"
    try:
        shell = shutil.which(name, path=os.pathsep.join(entries))
    finally:
        if previous is None:
            os.environ.pop(Shells.NO_CWD_EXE_LOOKUP_VAR, None)
        else:
            os.environ[Shells.NO_CWD_EXE_LOOKUP_VAR] = previous
    if not shell or not Path(shell).is_absolute() or Path(shell).resolve().is_relative_to(cwd):
        raise FileNotFoundError(Shells.SHELL_NOT_FOUND.format(name=name))
    return [shell, str(script_path)]


class ScriptLoader:
    """
    Loads and executes native script files directly.

    This class handles:
    - Discovery of script files in the workflows directory
    - Detection of script language from shebang or extension
    - Extraction of metadata from comments
    - Registration of scripts as Click commands
    - Execution of scripts using appropriate runtime
    """

    def __init__(self, workflows_dir: Path):
        """
        Initialize the script loader.

        Args:
            workflows_dir: Directory containing workflow scripts
        """
        self.workflows_dir = Path(workflows_dir).expanduser()
        # Canonical lockfile name shared with the IPFS sync path (push/pull) and
        # the rest of the codebase. Must match FileNames.COMMANDS_LOCK_JSON,
        # otherwise `sync update` writes a lockfile `sync push` cannot find.
        self.lockfile_path = self.workflows_dir / FileNames.COMMANDS_LOCK_JSON
        self.loaded_commands: dict[str, click.Command] = {}

    def discover_scripts(self) -> list[Path]:
        """
        Find all supported script files in the workflows directory.

        Returns:
            List of paths to script files, sorted by name
        """
        scripts: list[Path] = []

        if not self.workflows_dir.exists():
            logger.debug(f"Workflows directory does not exist: {self.workflows_dir}")
            return scripts

        include_test = os.environ.get("MCLI_INCLUDE_TEST_COMMANDS", "false").lower() == "true"

        for script_path in self.workflows_dir.rglob("*"):
            # Skip directories
            if script_path.is_dir():
                continue

            # Skip files with unsupported extensions
            if script_path.suffix not in SUPPORTED_EXTENSIONS:
                continue

            # Skip hidden files and directories (only check path relative to workflows_dir)
            try:
                relative_path = script_path.relative_to(self.workflows_dir)
                if any(part.startswith(".") for part in relative_path.parts):
                    continue
            except ValueError:
                # Not relative to workflows_dir, skip
                continue

            # Skip test scripts unless explicitly included
            if not include_test and script_path.stem.startswith(("test_", "test-")):
                logger.debug(f"Skipping test script: {script_path.name}")
                continue

            scripts.append(script_path)

        return sorted(scripts, key=lambda path: path.relative_to(self.workflows_dir).as_posix())

    def find_scripts_by_stem(self, stem: str) -> list[Path]:
        """Return all discovered scripts whose stem matches the given name.

        Args:
            stem: The base name (without extension) to search for

        Returns:
            List of matching script paths, sorted by name
        """
        return [p for p in self.discover_scripts() if p.stem == stem]

    def detect_language(self, script_path: Path) -> str:
        """
        Detect script language from shebang or extension.

        Priority:
        1. Shebang line (#!/usr/bin/env python)
        2. File extension (.py, .sh, etc.)

        Args:
            script_path: Path to the script file

        Returns:
            Language name (e.g., "python", "shell", "javascript")
        """
        # Special case for notebooks
        if script_path.suffix == ".ipynb":
            return "ipynb"

        try:
            # Check shebang first (more reliable)
            with open(script_path, encoding="utf-8", errors="ignore") as f:
                first_line = f.readline().strip()
                if first_line.startswith("#!"):
                    for lang, pattern in SHEBANG_PATTERNS.items():
                        if pattern.search(first_line):
                            logger.debug(f"Detected {lang} from shebang: {first_line}")
                            return lang
        except Exception as e:
            logger.warning(f"Failed to read shebang from {script_path}: {e}")

        # Fallback to extension
        language = SUPPORTED_EXTENSIONS.get(script_path.suffix, "unknown")
        if language != "unknown":
            logger.debug(f"Detected {language} from extension: {script_path.suffix}")
        else:
            logger.warning(f"Unknown language for {script_path}")

        return language

    def extract_metadata(self, script_path: Path, language: str) -> dict[str, Any]:
        """
        Extract metadata from script comments.

        Looks for @-prefixed metadata in comments:
            # @description: Backup utility for production databases
            # @version: 1.2.0
            # @author: John Doe
            # @group: data
            # @requires: psql, aws-cli
            # @tags: backup, database, production
            # @shell: bash

        Args:
            script_path: Path to the script file
            language: Script language

        Returns:
            Dictionary of extracted metadata with defaults
        """
        metadata = DEFAULT_METADATA.copy()
        metadata["requires"] = []  # Ensure fresh list
        metadata["tags"] = []  # Ensure fresh list

        # Handle notebooks separately
        if language == "ipynb":
            return self._extract_notebook_metadata(script_path)

        comment_prefix = COMMENT_PREFIX.get(language, "#")
        metadata_pattern = re.compile(rf"^{re.escape(comment_prefix)}\s*@(\w+):\s*(.+)$")

        try:
            with open(script_path, encoding="utf-8", errors="ignore") as f:
                for line in f:
                    line = line.strip()
                    match = metadata_pattern.match(line)
                    if match:
                        key, value = match.groups()
                        key = key.strip().lower()
                        value = value.strip()

                        if key in ["requires", "tags"]:
                            # Handle comma-separated lists
                            metadata[key] = [v.strip() for v in value.split(",") if v.strip()]
                        else:
                            metadata[key] = value

                        logger.debug(f"Extracted metadata: {key} = {value}")

        except Exception as e:
            logger.warning(f"Failed to extract metadata from {script_path}: {e}")

        # Set default description if not provided
        if not metadata.get("description"):
            metadata["description"] = f"{script_path.stem} command"

        return metadata

    def _extract_notebook_metadata(self, notebook_path: Path) -> dict[str, Any]:
        """
        Extract metadata from Jupyter notebook.

        Looks for metadata in notebook's metadata.mcli section.

        Args:
            notebook_path: Path to the notebook file

        Returns:
            Dictionary of extracted metadata
        """
        metadata = DEFAULT_METADATA.copy()
        metadata["requires"] = []
        metadata["tags"] = []

        try:
            with open(notebook_path, encoding="utf-8") as f:
                notebook = json.load(f)

            # Check for mcli metadata section
            mcli_metadata = notebook.get("metadata", {}).get("mcli", {})
            if mcli_metadata:
                for key in ["description", "version", "author", "group", "requires", "tags"]:
                    if key in mcli_metadata:
                        metadata[key] = mcli_metadata[key]

            # Fallback: try to extract from first markdown cell
            if not metadata.get("description"):
                cells = notebook.get("cells", [])
                for cell in cells:
                    if cell.get("cell_type") == "markdown":
                        source = "".join(cell.get("source", []))
                        # Look for first heading or paragraph
                        lines = source.strip().split("\n")
                        for line in lines:
                            line = line.strip()
                            if line and not line.startswith("#"):
                                metadata["description"] = line[:200]  # Limit length
                                break
                            elif line.startswith("# "):
                                metadata["description"] = line[2:].strip()
                                break
                        break

        except Exception as e:
            logger.warning(f"Failed to extract notebook metadata from {notebook_path}: {e}")

        if not metadata.get("description"):
            metadata["description"] = f"{notebook_path.stem} notebook"

        return metadata

    def calculate_hash(self, script_path: Path) -> str:
        """
        Calculate SHA256 hash of script file.

        Args:
            script_path: Path to the script file

        Returns:
            Hexadecimal hash string prefixed with "sha256:"
        """
        try:
            with open(script_path, "rb") as f:
                hash_value = hashlib.sha256(f.read()).hexdigest()
                return f"sha256:{hash_value}"
        except Exception as e:
            logger.error(f"Failed to calculate hash for {script_path}: {e}")
            return ""

    def get_script_info(self, script_path: Path) -> dict[str, Any]:
        """
        Get complete information about a script.

        Args:
            script_path: Path to the script file

        Returns:
            Dictionary containing script metadata, language, hash, etc.
        """
        language = self.detect_language(script_path)
        metadata = self.extract_metadata(script_path, language)
        content_hash = self.calculate_hash(script_path)

        try:
            mtime = datetime.fromtimestamp(script_path.stat().st_mtime).isoformat() + "Z"
        except Exception:
            mtime = datetime.utcnow().isoformat() + "Z"

        # Record the path relative to the workflows dir (POSIX, forward slashes)
        # so the IPFS sync path can locate and reconstruct scripts living in
        # group subdirectories. Falls back to the bare name if the script is
        # somehow outside the workflows dir.
        try:
            relative_file = script_path.relative_to(self.workflows_dir).as_posix()
        except ValueError:
            relative_file = script_path.name

        return {
            "file": relative_file,
            "language": language,
            "content_hash": content_hash,
            "version": metadata.get("version", "1.0.0"),
            "group": metadata.get("group", "workflows"),
            "description": metadata.get("description", ""),
            "author": metadata.get("author", ""),
            "requires": metadata.get("requires", []),
            "tags": metadata.get("tags", []),
            "shell": metadata.get("shell", "bash") if language == "shell" else None,
            "last_modified": mtime,
        }

    def load_python_command(
        self, script_path: Path, metadata: dict[str, Any]
    ) -> Optional[click.Command]:
        """
        Load Python script with Click decorators.

        If the script has @requires dependencies, it will be executed via subprocess
        in the appropriate virtual environment. Otherwise, it's loaded in-process.

        Args:
            script_path: Path to the Python script
            metadata: Script metadata

        Returns:
            Click command/group or None if loading failed
        """
        requires = metadata.get("requires", [])

        # If script has dependencies, use subprocess execution with venv
        if requires:
            return self._load_python_with_deps(script_path, metadata)

        # No dependencies - load in-process (original behavior)
        return self._load_python_inprocess(script_path, metadata)

    def _load_python_inprocess(
        self, script_path: Path, metadata: dict[str, Any]
    ) -> Optional[click.Command]:
        """
        Load Python script in-process via importlib.

        Args:
            script_path: Path to the Python script
            metadata: Script metadata

        Returns:
            Click command/group or None if loading failed
        """
        name = script_path.stem
        module_name = f"mcli_workflow_{name}"

        try:
            # Load the module directly from file
            spec = importlib.util.spec_from_file_location(module_name, script_path)
            if not spec or not spec.loader:
                logger.error(f"Failed to create spec for {script_path}")
                return None

            module = importlib.util.module_from_spec(spec)
            sys.modules[module_name] = module
            spec.loader.exec_module(module)

            # Look for a command or command group in the module
            # Prioritize Groups over Commands
            command_obj = None
            found_commands: list[click.Command] = []

            for attr_name in dir(module):
                attr = getattr(module, attr_name)
                if isinstance(attr, click.Group):
                    command_obj = attr
                    break
                elif isinstance(attr, click.Command):
                    found_commands.append(attr)

            if not command_obj and found_commands:
                command_obj = found_commands[0]

            if command_obj:
                logger.debug(f"Loaded Python command: {name}")
                return command_obj
            else:
                logger.warning(f"No Click command found in: {script_path}")
                return None

        except Exception as e:
            logger.error(f"Failed to load Python command {name}: {e}")
            return None

    def _load_python_with_deps(self, script_path: Path, metadata: dict[str, Any]) -> click.Command:
        """
        Create Click wrapper for Python script with dependencies.

        Executes the script via subprocess in the appropriate virtual environment.

        Args:
            script_path: Path to the Python script
            metadata: Script metadata

        Returns:
            Click command that executes the Python script in venv
        """
        name = script_path.stem
        description = metadata.get("description", "Python command")
        requires = metadata.get("requires", [])

        @click.command(
            name=name,
            help=description,
            context_settings={
                "ignore_unknown_options": True,
                "allow_extra_args": True,
                "allow_interspersed_args": False,
            },
        )
        @click.argument("args", nargs=-1, type=click.UNPROCESSED)
        @click.pass_context
        def python_venv_command(ctx: click.Context, args: tuple[str, ...]) -> None:
            """Execute Python script with dependencies in venv."""
            try:
                # Get workspace directory from script location
                workspace_dir = script_path.parent

                # Initialize environment manager
                env_manager = PyEnvManager(workspace_dir=workspace_dir)

                # Check and install dependencies
                if not env_manager.check_and_install_deps(requires, name):
                    click.echo("Dependency installation cancelled or failed.", err=True)
                    ctx.exit(1)
                    return

                # Execute in venv (inherits stdio when TTY, captures otherwise)
                logger.info(f"Executing Python command in venv: {name}")
                result = env_manager.execute_in_venv(
                    script_path,
                    list(args),
                    env={"MCLI_COMMAND": name},
                )

                # Only echo captured output (non-TTY mode)
                if result.stdout:
                    click.echo(result.stdout, nl=False)
                if result.stderr:
                    click.echo(result.stderr, nl=False, err=True)

                if result.returncode != 0:
                    logger.warning(f"Python command {name} exited with code {result.returncode}")
                    ctx.exit(result.returncode)

            except Exception as e:
                logger.error(f"Failed to execute Python command {name}: {e}")
                click.echo(f"Error executing Python command: {e}", err=True)
                ctx.exit(1)

        return python_venv_command

    def load_shell_command(self, script_path: Path, metadata: dict[str, Any]) -> click.Command:
        """
        Create Click wrapper for shell script.

        Args:
            script_path: Path to the shell script
            metadata: Script metadata

        Returns:
            Click command that executes the shell script
        """
        name = script_path.stem
        description = metadata.get("description", "Shell command")

        @click.command(
            name=name,
            help=description,
            context_settings={
                "ignore_unknown_options": True,
                "allow_extra_args": True,
                "allow_interspersed_args": False,
            },
        )
        @click.argument("args", nargs=-1, type=click.UNPROCESSED)
        @click.pass_context
        def shell_command(ctx: click.Context, args: tuple[str, ...]) -> None:
            """Execute shell script command."""
            try:
                env = prepare_shell_environment(name, metadata.get("requires") or [])
            except ToolInstallError as exc:
                click.echo(str(exc), err=True)
                ctx.exit(1)

            env["MCLI_COMMAND"] = name
            try:
                # Make script executable if not already
                script_path.chmod(script_path.stat().st_mode | stat.S_IXUSR)

                logger.info(f"Executing shell command: {name}")

                # Check if we're running in a terminal (TTY)
                # If so, use inherited stdio for real-time/interactive output
                # Otherwise, capture output for piping/testing
                is_tty = sys.stdout.isatty()

                if is_tty:
                    # Interactive mode: inherit stdio for real-time output
                    # Intentionally no timeout — user-invoked scripts may be long-running
                    process = subprocess.Popen(
                        _shell_script_argv(script_path, metadata) + list(args),
                        env=env,
                    )
                    register_subprocess(process)
                    returncode = process.wait()
                else:
                    # Non-interactive: capture and print output
                    # Intentionally no timeout — user-invoked scripts may be long-running
                    process = subprocess.Popen(
                        _shell_script_argv(script_path, metadata) + list(args),
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                        text=True,
                        env=env,
                    )
                    register_subprocess(process)
                    stdout, stderr = process.communicate()
                    if stdout:
                        click.echo(stdout, nl=False)
                    if stderr:
                        click.echo(stderr, nl=False, err=True)
                    returncode = process.returncode

                if returncode != 0:
                    logger.warning(f"Shell command {name} exited with code {returncode}")
                    ctx.exit(returncode)

            except Exception as e:
                logger.error(f"Failed to execute shell command {name}: {e}")
                click.echo(f"Error executing shell command: {e}", err=True)
                ctx.exit(1)

        return shell_command

    def load_bun_command(self, script_path: Path, metadata: dict[str, Any]) -> click.Command:
        """
        Create Click wrapper for JavaScript/TypeScript script using Bun.

        Args:
            script_path: Path to the JS/TS script
            metadata: Script metadata

        Returns:
            Click command that executes the script with Bun
        """
        name = script_path.stem
        description = metadata.get("description", "JavaScript/TypeScript command")
        language = "TypeScript" if script_path.suffix == ".ts" else "JavaScript"

        @click.command(
            name=name,
            help=description,
            context_settings={
                "ignore_unknown_options": True,
                "allow_extra_args": True,
                "allow_interspersed_args": False,
            },
        )
        @click.argument("args", nargs=-1, type=click.UNPROCESSED)
        @click.pass_context
        def bun_command(ctx: click.Context, args: tuple[str, ...]) -> None:
            """Execute JS/TS script with Bun."""
            # Check if bun is available
            bun_path = shutil.which("bun")
            if not bun_path:
                click.echo(
                    f"Error: Bun is required to run {language} scripts. "
                    "Install from https://bun.sh",
                    err=True,
                )
                ctx.exit(1)
                return

            try:
                logger.info(f"Executing {language} command with Bun: {name}")
                # Intentionally no timeout — user-invoked scripts may be long-running
                process = subprocess.Popen(
                    [bun_path, "run", str(script_path)] + list(args),
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    env={**os.environ, "MCLI_COMMAND": name},
                )

                register_subprocess(process)

                stdout, stderr = process.communicate()

                if stdout:
                    click.echo(stdout, nl=False)
                if stderr:
                    click.echo(stderr, nl=False, err=True)

                if process.returncode != 0:
                    logger.warning(f"Bun command {name} exited with code {process.returncode}")
                    ctx.exit(process.returncode)

            except Exception as e:
                logger.error(f"Failed to execute Bun command {name}: {e}")
                click.echo(f"Error executing {language} command: {e}", err=True)
                ctx.exit(1)

        return bun_command

    def load_ipynb_command(self, script_path: Path, metadata: dict[str, Any]) -> click.Command:
        """
        Create Click wrapper for Jupyter notebook using papermill.

        Args:
            script_path: Path to the notebook file
            metadata: Script metadata

        Returns:
            Click command that executes the notebook
        """
        name = script_path.stem
        description = metadata.get("description", "Jupyter notebook command")

        @click.command(name=name, help=description)
        @click.option(
            "--param",
            "-p",
            multiple=True,
            type=(str, str),
            help="Parameter key-value pairs (can be used multiple times)",
        )
        @click.option(
            "--output",
            "-o",
            type=click.Path(),
            help="Output notebook path (default: {name}.output.ipynb)",
        )
        @click.option(
            "--no-output",
            is_flag=True,
            help="Don't save output notebook",
        )
        @click.pass_context
        def notebook_command(
            ctx: click.Context,
            param: tuple[tuple[str, str], ...],
            output: Optional[str],
            no_output: bool,
        ) -> None:
            """Execute Jupyter notebook with papermill."""
            try:
                import papermill as pm
            except ImportError:
                click.echo(
                    "Error: papermill is required to run Jupyter notebooks. "
                    "Install with: pip install papermill",
                    err=True,
                )
                ctx.exit(1)
                return

            try:
                # Build parameters dict
                parameters = dict(param)

                # Determine output path
                if no_output:
                    fd, output_path = tempfile.mkstemp(suffix=".ipynb")
                    os.close(fd)
                elif output:
                    output_path = output
                else:
                    output_path = str(script_path.with_suffix(".output.ipynb"))

                logger.info(f"Executing notebook: {name}")
                click.echo(f"Running notebook: {script_path.name}")

                pm.execute_notebook(
                    str(script_path),
                    output_path,
                    parameters=parameters,
                    progress_bar=True,
                )

                if no_output:
                    Path(output_path).unlink(missing_ok=True)
                    click.echo("Notebook executed successfully (output discarded)")
                else:
                    click.echo(f"Output saved to: {output_path}")

            except Exception as e:
                logger.error(f"Failed to execute notebook {name}: {e}")
                click.echo(f"Error executing notebook: {e}", err=True)
                ctx.exit(1)

        return notebook_command

    def load_command(self, script_path: Path) -> Optional[click.Command]:
        """
        Load a script file as a Click command.

        Args:
            script_path: Path to the script file

        Returns:
            Click command or None if loading failed
        """
        language = self.detect_language(script_path)
        metadata = self.extract_metadata(script_path, language)

        if language == "python":
            return self.load_python_command(script_path, metadata)
        elif language == "shell":
            return self.load_shell_command(script_path, metadata)
        elif language in ("javascript", "typescript"):
            return self.load_bun_command(script_path, metadata)
        elif language == "ipynb":
            return self.load_ipynb_command(script_path, metadata)
        else:
            logger.warning(f"Unsupported language '{language}' for {script_path}")
            return None

    def register_all_commands(self, target_group: click.Group) -> int:
        """
        Discover and register all script commands with a Click group.

        Args:
            target_group: Click group to register commands with

        Returns:
            Number of successfully registered commands
        """
        scripts = self.discover_scripts()
        registered = 0

        for script_path in scripts:
            try:
                command = self.load_command(script_path)
                if command:
                    name = script_path.stem
                    target_group.add_command(command, name=name)
                    self.loaded_commands[name] = command
                    registered += 1
                    logger.debug(f"Registered script command: {name}")
            except Exception as e:
                logger.error(f"Failed to register {script_path}: {e}")

        if registered:
            logger.info(f"Registered {registered} script command(s)")

        return registered

    def generate_lockfile(self) -> dict[str, Any]:
        """
        Generate lockfile data for all scripts.

        Returns:
            Dictionary containing lockfile data with v2 schema
        """
        scripts = self.discover_scripts()
        existing_lockfile = self.load_lockfile()
        existing_commands_value = existing_lockfile.get("commands", {}) if existing_lockfile else {}
        existing_commands = (
            existing_commands_value if isinstance(existing_commands_value, dict) else {}
        )
        commands: dict[str, Any] = {}
        can_reuse_entries = bool(
            existing_lockfile
            and existing_lockfile.get("version") == LOCKFILE_SCHEMA_VERSION
            and isinstance(existing_commands_value, dict)
        )

        lockfile_data: dict[str, Any] = {
            "version": LOCKFILE_SCHEMA_VERSION,
            "generated_at": datetime.utcnow().isoformat() + "Z",
            "commands": commands,
        }

        keys = self._assign_command_keys(scripts)
        for script_path in scripts:
            info = self.get_script_info(script_path)
            command_key = keys[script_path]
            existing_info = existing_commands.get(command_key)
            if (
                can_reuse_entries
                and isinstance(existing_info, dict)
                and self._is_valid_utc_timestamp(existing_info.get("last_modified"))
                and self._semantic_command_info(existing_info) == self._semantic_command_info(info)
            ):
                commands[command_key] = existing_info
            else:
                commands[command_key] = info

        if (
            existing_lockfile
            and existing_lockfile.get("version") == lockfile_data["version"]
            and existing_commands == commands
            and self._is_valid_utc_timestamp(existing_lockfile.get("generated_at"))
        ):
            lockfile_data["generated_at"] = existing_lockfile["generated_at"]

        return lockfile_data

    @staticmethod
    def _semantic_command_info(command_info: Any) -> Any:
        """Return command metadata without filesystem-derived volatile fields."""
        if not isinstance(command_info, dict):
            return command_info
        return {
            key: value for key, value in command_info.items() if key not in VOLATILE_COMMAND_FIELDS
        }

    @staticmethod
    def _is_valid_utc_timestamp(value: Any) -> bool:
        """Return whether a value is an ISO timestamp with an explicit UTC offset."""
        if not isinstance(value, str):
            return False
        try:
            normalized = f"{value[:-1]}+00:00" if value.endswith("Z") else value
            timestamp = datetime.fromisoformat(normalized)
        except ValueError:
            return False
        return timestamp.tzinfo is not None and timestamp.utcoffset() == timedelta(0)

    def _assign_command_keys(self, scripts: list[Path]) -> dict[Path, str]:
        """Assign a unique lockfile/command key to every discovered script.

        Without this, scripts were keyed by bare ``stem`` and any two sharing a
        stem (``commit.py`` + ``commit.sh``, or the same name in different group
        subdirectories) collapsed to one entry — the later silently overwrote
        the earlier, so ``mcli sync`` dropped the shadowed script entirely.

        Keys follow the ``name:lang`` disambiguation convention already used by
        ``mcli list`` / ``mcli run`` (see docs/features/LANGUAGE_SUFFIX.md):

        - unique stem            -> bare ``stem``
        - stem collision         -> ``stem:lang`` (e.g. ``commit:py``)
        - stem+lang both collide -> ``stem:lang:<dir-slug>`` so identically
          named/typed scripts in different directories are each preserved
          (deterministic, derived from the relative parent path).
        """
        from collections import Counter

        stem_counts = Counter(p.stem for p in scripts)

        # First pass: bare stem when unique, else stem:lang.
        provisional: dict[Path, str] = {}
        for p in scripts:
            if stem_counts[p.stem] > 1:
                suffix = LANGUAGE_TO_SUFFIX.get(self.detect_language(p), "x")
                provisional[p] = f"{p.stem}:{suffix}"
            else:
                provisional[p] = p.stem

        # Second pass: resolve any residual collisions (same stem+lang across
        # different directories) using a stable slug from the relative parent.
        key_counts = Counter(provisional.values())
        keys: dict[Path, str] = {}
        for p in scripts:
            key = provisional[p]
            if key_counts[key] > 1:
                try:
                    parent = p.relative_to(self.workflows_dir).parent.as_posix()
                except ValueError:
                    parent = p.parent.name
                slug = parent.strip("/").replace("/", "-") or "root"
                key = f"{key}:{slug}"
            keys[p] = key

        # Final guard: never emit duplicate keys. If two scripts still map to the
        # same key (pathological), append a deterministic numeric suffix instead
        # of silently dropping one.
        seen: dict[str, int] = {}
        for p in sorted(scripts, key=lambda x: x.as_posix()):
            base = keys[p]
            if base in seen:
                seen[base] += 1
                keys[p] = f"{base}:{seen[base]}"
            else:
                seen[base] = 0
        return keys

    def save_lockfile(self) -> bool:
        """
        Save lockfile to disk.

        Returns:
            True if successful, False otherwise
        """
        try:
            lockfile_data = self.generate_lockfile()
            serialized_lockfile = json.dumps(lockfile_data, indent=2)
            if (
                self.lockfile_path.exists()
                and self.lockfile_path.read_text() == serialized_lockfile
            ):
                logger.debug(f"Lockfile unchanged: {self.lockfile_path}")
                return True
            with open(self.lockfile_path, "w") as f:
                file_lock.lock(f.fileno())
                try:
                    f.write(serialized_lockfile)
                finally:
                    f.flush()
                    file_lock.unlock(f.fileno())
            logger.info(f"Saved lockfile: {self.lockfile_path}")
            return True
        except Exception as e:
            logger.error(f"Failed to save lockfile: {e}")
            return False

    def load_lockfile(self) -> Optional[dict[str, Any]]:
        """
        Load lockfile from disk.

        Returns:
            Lockfile data or None if not found/invalid
        """
        if not self.lockfile_path.exists():
            return None

        try:
            with open(self.lockfile_path) as f:
                file_lock.lock(f.fileno())
                try:
                    data = json.load(f)
                finally:
                    file_lock.unlock(f.fileno())
            if not isinstance(data, dict) or "commands" not in data:
                logger.warning(f"Invalid lockfile format, regenerating: {self.lockfile_path}")
                return None
            return data
        except Exception as e:
            logger.error(f"Failed to load lockfile: {e}")
            return None

    def verify_lockfile(self) -> dict[str, Any]:
        """
        Verify scripts match the lockfile.

        Returns:
            Dictionary with verification results:
            - valid: bool - True if all scripts match
            - missing: list - Scripts in lockfile but not found
            - extra: list - Scripts on disk but not in lockfile
            - hash_mismatch: list - Scripts with different content hash
            - version_mismatch: list - Scripts with different version
        """
        result = {
            "valid": True,
            "missing": [],
            "extra": [],
            "hash_mismatch": [],
            "version_mismatch": [],
        }

        lockfile = self.load_lockfile()
        if not lockfile:
            result["valid"] = False
            return result

        locked_commands = lockfile.get("commands", {})
        # Key disk scripts with the SAME disambiguation scheme used to write the
        # lockfile, otherwise colliding stems (commit.py/commit.sh) would be
        # reported as false missing/extra drift.
        discovered = self.discover_scripts()
        current_scripts = {key: p for p, key in self._assign_command_keys(discovered).items()}

        # Check for missing scripts (in lockfile but not on disk)
        for name in locked_commands:
            if name not in current_scripts:
                result["missing"].append(name)
                result["valid"] = False

        # Check for extra scripts (on disk but not in lockfile)
        for name in current_scripts:
            if name not in locked_commands:
                result["extra"].append(name)
                result["valid"] = False

        # Check hash and version for existing scripts
        for name, script_path in current_scripts.items():
            if name not in locked_commands:
                continue

            locked = locked_commands[name]
            current_hash = self.calculate_hash(script_path)
            language = self.detect_language(script_path)
            current_metadata = self.extract_metadata(script_path, language)

            if current_hash != locked.get("content_hash"):
                result["hash_mismatch"].append(name)
                result["valid"] = False

            if current_metadata.get("version") != locked.get("version"):
                result["version_mismatch"].append(name)
                # Version mismatch alone doesn't invalidate (hash is primary)

        return result


def get_script_loader(global_mode: bool = False) -> ScriptLoader:
    """
    Get a ScriptLoader instance for the appropriate directory.

    Args:
        global_mode: If True, use global workflows directory

    Returns:
        ScriptLoader instance
    """
    from mcli.lib.paths import get_custom_commands_dir

    workflows_dir = get_custom_commands_dir(global_mode=global_mode)
    return ScriptLoader(workflows_dir)
