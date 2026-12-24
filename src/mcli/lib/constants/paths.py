"""File and directory path constants for mcli.

This module defines all file and directory names used throughout the mcli application.
Using these constants ensures consistency across the codebase.
"""


class DirNames:
    """Directory name constants."""

    MCLI = ".mcli"
    GIT = ".git"
    GIT_HOOKS = "hooks"
    LOGS = "logs"
    CONFIG = "config"
    DATA = "data"
    CACHE = "cache"
    PLUGINS = "plugins"
    COMMANDS = "commands"
    WORKFLOWS = "workflows"
    LOCAL = ".local"
    CONFIG_DIR = ".config"
    MACOS_CONFIG_DIR = "Library/Application Support"
    REPOS = "repos"
    MCLI_COMMANDS = "mcli-commands"
    VENV = "venv"
    DOT_VENV = ".venv"
    DOT_ENV = ".env"
    ENV = "env"
    PYCACHE = "__pycache__"
    RESOURCES = "resources"
    MODELS = "models"
    SCRIPTS = "scripts"
    PRIVATE = "private"
    APP = "app"
    SELF = "self"
    WORKFLOW = "workflow"
    PUBLIC = "public"
    SRC = "src"
    LIB = "Lib"
    SITE_PACKAGES = "site-packages"
    GLOBAL_VENV = "venv"  # Global venv directory name under ~/.mcli/
    SERVICES = "services"
    SERVICES_PIDS = "pids"
    SERVICES_LOGS = "logs"
    SERVICES_STATE = "state"


class FileNames:
    """File name constants."""

    CONFIG_TOML = "config.toml"
    GITIGNORE = ".gitignore"
    PRE_PUSH_HOOK = "pre-push"
    STORE_CONF = "store.conf"
    COMMANDS_LOCK_JSON = "commands.lock.json"
    # Legacy lockfile name (pre-v8.0.49); still skipped by loaders so a stale
    # straggler is never parsed as a command.
    WORKFLOWS_LOCK_JSON = "workflows.lock.json"
    SYNC_CACHE_JSON = ".sync_cache.json"
    LSH_ENV = "lsh.env"
    README_MD = "README.md"
    ENV = ".env"
    ENV_EXAMPLE = ".env.example"
    SETUP_PY = "setup.py"
    SETUP_CFG = "setup.cfg"
    INIT_PY = "__init__.py"
    DS_STORE = ".DS_Store"
    PYPROJECT_TOML = "pyproject.toml"
    REQUIREMENTS_TXT = "requirements.txt"
    IPFS_SYNC_HISTORY_JSON = "ipfs_sync_history.json"
    IPFS_DAEMON_PID = "ipfs-daemon.pid"
    COMMANDS_JSON = "commands.json"
    ACT_EVENT_JSON = "event.json"
    ACT_INPUT = ".input"
    ACT_RC = ".actrc"
    ACT_USER_RC = "act/actrc"  # below the user's config directory


class PathPatterns:
    """File path patterns for matching."""

    BACKUP = "*.backup"
    TEST_PREFIX = ("test_", "test-")
    GITIGNORE_DEFAULT_CONTENT = "*.backup\n.DS_Store\n"


class GitIgnorePatterns:
    """Common .gitignore patterns."""

    BACKUP = "*.backup"
    DS_STORE = ".DS_Store"
    PYCACHE = "__pycache__/"
    PYPROJECT_LOCAL = "*.pyc"
    VENV = "venv/"
    DOT_VENV = ".venv/"
    ENV_LOCAL = ".env.local"
    DIST = "dist/"
    BUILD = "build/"
    EGG_INFO = "*.egg-info/"


class VenvPaths:
    """Virtual environment path constants."""

    LOCAL_VENV_NAMES = [".venv", "venv"]
    BIN_DIR_UNIX = "bin"
    BIN_DIR_WINDOWS = "Scripts"
    PYTHON_UNIX = "python"
    PYTHON_WINDOWS = "python.exe"

    # Framework runtime primitives that mcli python workflows assume are
    # importable. The generated script templates `import click` unconditionally,
    # so an isolated (bare) global venv must be seeded with these even when a
    # script omits them from its @requires metadata.
    BASE_RUNTIME_PACKAGES = ["click"]


__all__ = ["DirNames", "FileNames", "PathPatterns", "GitIgnorePatterns", "VenvPaths"]
