"""Default value constants for mcli.

This module defines all default values used throughout the mcli application.
Using these constants ensures consistency and makes configuration easier.
"""

from typing import List


class TraceLogs:
    """Limits for the runtime and system trace logs (mcli_trace_*.log, mcli_system_*.log).

    Tracing writes one line per Python call, so an unbounded file grows by
    gigabytes a day. Each file rotates at MAX_BYTES and keeps BACKUP_COUNT
    old copies; files older than RETENTION_DAYS are deleted when the logger
    starts. MCLI_TRACE_LOG_MAX_BYTES and MCLI_TRACE_LOG_RETENTION_DAYS override.
    """

    MAX_BYTES = 50 * 1024 * 1024
    BACKUP_COUNT = 2
    RETENTION_DAYS = 7
    PRUNE_GLOBS: list[str] = ["mcli_trace_*.log*", "mcli_system_*.log*"]


class Editors:
    """Editor-related constants."""

    DEFAULT = "vim"
    FALLBACK_LIST: list[str] = ["vim", "nano", "code", "subl", "atom", "emacs"]


class Shells:
    """Shell-related constants."""

    DEFAULT = "bash"
    DEFAULT_PATH = "/bin/bash"
    SUPPORTED: list[str] = ["bash", "zsh", "fish", "sh"]
    # Interpreters a shell workflow may name in ``@shell`` on Windows (bare names).
    WINDOWS_ALLOWED: tuple[str, ...] = ("bash", "sh", "zsh")
    # Stops Windows exe lookup from searching the current directory first.
    NO_CWD_EXE_LOOKUP_VAR = "NoDefaultCurrentDirectoryInExePath"
    SHELL_NOT_ALLOWED = "shell {name!r} is not allowed; use one of {allowed}"
    SHELL_NOT_FOUND = "{name} not found on PATH (current directory is not searched)"


class URLs:
    """URL constants for various services."""

    # Local development
    LSH_API_DEFAULT = "http://localhost:3030"
    OLLAMA_DEFAULT = "http://localhost:8080"
    LOCALHOST = "http://localhost"

    # Trading/Finance APIs
    ALPACA_PAPER = "https://paper-api.alpaca.markets"
    ALPACA_DATA = "https://data.alpaca.markets"
    ALPACA_LIVE = "https://api.alpaca.markets"

    # GitHub APIs
    GITHUB_API = "https://api.github.com"
    GITHUB_API_MCLI = "https://api.github.com/repos/gwicho38/mcli"
    GITHUB_API_ACTIONS = "https://api.github.com/repos/gwicho38/mcli/actions/runs"
    GITHUB_ISSUES_MCLI = "https://github.com/gwicho38/mcli/issues"

    # PyPI
    PYPI_API = "https://pypi.org/pypi"
    PYPI_MCLI = "https://pypi.org/pypi/mcli-framework/json"

    # MLFlow
    MLFLOW_DEFAULT = "http://localhost:5000"


class Languages:
    """Programming language constants."""

    PYTHON = "python"
    SHELL = "shell"
    BASH = "bash"
    ZSH = "zsh"
    FISH = "fish"
    JAVASCRIPT = "javascript"
    TYPESCRIPT = "typescript"


class LogLevels:
    """Logging level constants."""

    DEBUG = "DEBUG"
    INFO = "INFO"
    WARNING = "WARNING"
    ERROR = "ERROR"
    CRITICAL = "CRITICAL"
    NOTSET = "NOTSET"


class HTTPMethods:
    """HTTP method constants."""

    GET = "GET"
    POST = "POST"
    PUT = "PUT"
    PATCH = "PATCH"
    DELETE = "DELETE"
    HEAD = "HEAD"
    OPTIONS = "OPTIONS"


class Timeouts:
    """Timeout constants (in seconds)."""

    DEFAULT_HTTP = 30
    LONG_RUNNING = 300
    SHORT = 10
    VERY_SHORT = 5


class DateFormats:
    """Date and time format constants."""

    ISO_8601 = "%Y-%m-%dT%H:%M:%S"
    ISO_8601_WITH_Z = "%Y-%m-%dT%H:%M:%SZ"
    ISO_8601_MS = "%Y-%m-%dT%H:%M:%S.%f"
    DATE_ONLY = "%Y-%m-%d"
    TIME_ONLY = "%H:%M:%S"
    HUMAN_READABLE = "%Y-%m-%d %H:%M:%S"


class Encoding:
    """Text encoding constants."""

    UTF8 = "utf-8"
    ASCII = "ascii"
    LATIN1 = "latin-1"


class ServiceDefaults:
    """Service management default values."""

    GRACEFUL_TIMEOUT = 10
    HEALTH_CHECK_INTERVAL = 30
    HEALTH_CHECK_TIMEOUT = 5
    RESTART_DELAY = 2
    MAX_RESTART_ATTEMPTS = 5
    RESTART_WINDOW = 300
    LOG_TAIL_LINES = 50
    DEFAULT_HOST = "127.0.0.1"
    DEFAULT_PORT = 8000
    # Process identity (PID reuse guard): allowed drift between the recorded and the
    # current psutil create_time(), and the grace for legacy states that only have the
    # whole-second wall-clock started_at.
    CREATE_TIME_TOLERANCE = 2.0
    LEGACY_START_GRACE = 5.0


class IpfsDefaults:
    """IPFS daemon and setup default values."""

    API_PORT = 5001
    GATEWAY_PORT = 8080
    SWARM_PORT = 4001
    API_ADDRESS = "http://127.0.0.1:5001"
    GATEWAY_ADDRESS = "http://127.0.0.1:8080"
    DAEMON_COMMAND = ("ipfs", "daemon")
    DAEMON_STOP_TIMEOUT = 30
    INSTALL_COMMANDS = {
        "brew": ["brew", "install", "ipfs"],
        "apt-get": ["sudo", "apt-get", "install", "-y", "kubo"],
        "dnf": ["sudo", "dnf", "install", "-y", "kubo"],
        "winget": ["winget", "install", "IPFS.IPFS"],
        "choco": ["choco", "install", "ipfs", "-y"],
    }

    # IPNS settings
    IPNS_KEY_PREFIX = "mcli-"
    IPNS_KEY_DERIVATION_CONTEXT = "mcli-ipns-v1"
    IPNS_PUBLISH_TIMEOUT = 120
    IPNS_RESOLVE_TIMEOUT = 30
    IPNS_LIFETIME = "87600h"
    KUBO_API_URL = "http://127.0.0.1:5001/api/v0"
    DAEMON_STARTUP_TIMEOUT = 15
    DAEMON_POLL_INTERVAL_MS = 500


class ActOutputMarkers:
    """Patterns in `act` output that `mcli ci preflight` classifies (#247)."""

    # act prints one per job it actually executed (runner/job_executor.go).
    JOB_RESULT_PATTERN = r"\U0001F3C1\s+Job (succeeded|failed)"
    JOB_SUCCEEDED = "succeeded"
    JOB_FAILED = "failed"
    # Lower-case substrings meaning the container runtime could not be reached.
    DOCKER_UNREACHABLE = (
        "cannot connect to the docker daemon",
        "is the docker daemon running",
        "error during connect",
        "failed to connect to the docker api",
    )


class ActEvent:
    """The event payload `mcli ci preflight` gives act (#233)."""

    PATH_FLAG = "--eventpath"
    TEMP_DIR_PREFIX = "mcli-ci-event-"
    REPO_URL = "https://github.com/{slug}"
    # actrc flags with which a user sets the event payload themselves.
    USER_FLAGS_PATTERN = r"\s*(?:-e|--(?:eventpath|input|input-file)(?:[\s=]|$))"


class NativeGateProbe:
    """How `mcli ci preflight` finds a repo's `make ci-native` without running it."""

    # Print make's rule database (-p) for a goal no Makefile defines, without
    # built-in rules (-rR) or building anything (-q).
    MAKE_DB_FLAGS = "-pRrq"
    PROBE_GOAL = ".mcli-ci-no-such-target"
    # make's marker above a name that is only ever a prerequisite (no rule).
    NOT_A_TARGET = "# Not a target:"


class ImportDefaults:
    """Import command default values."""

    MAX_FILE_SIZE = 10 * 1024 * 1024  # 10 MB
    DEFAULT_GROUP = "imported"
    BINARY_CHECK_SIZE = 8192
    REJECTED_EXTENSIONS = frozenset(
        {
            ".md",
            ".txt",
            ".csv",
            ".json",
            ".yaml",
            ".yml",
            ".xml",
            ".html",
            ".css",
            ".svg",
            ".png",
            ".jpg",
            ".gif",
            ".pdf",
            ".zip",
            ".tar",
            ".gz",
            ".lock",
            ".toml",
            ".ini",
            ".cfg",
            ".conf",
            ".log",
            ".env",
        }
    )
    WRAPPER_INTERPRETERS = {
        ".rb": "ruby",
        ".pl": "perl",
        ".lua": "lua",
        ".r": "Rscript",
        ".R": "Rscript",
        ".php": "php",
        ".swift": "swift",
        ".go": "go run",
    }


__all__ = [
    "Editors",
    "Shells",
    "URLs",
    "Languages",
    "LogLevels",
    "HTTPMethods",
    "Timeouts",
    "DateFormats",
    "Encoding",
    "ServiceDefaults",
    "IpfsDefaults",
    "ImportDefaults",
]
