"""Environment variable name constants for mcli.

This module defines all environment variable names used throughout the mcli application.
Using these constants ensures consistency and makes it easier to track environment variable usage.
"""


class EnvVars:
    """Environment variable names used in mcli."""

    # MCLI-specific configuration
    MCLI_TRACE_LEVEL = "MCLI_TRACE_LEVEL"
    MCLI_TRACE_LOG_MAX_BYTES = "MCLI_TRACE_LOG_MAX_BYTES"
    MCLI_TRACE_LOG_RETENTION_DAYS = "MCLI_TRACE_LOG_RETENTION_DAYS"
    MCLI_CONFIG = "MCLI_CONFIG"
    MCLI_HOME = "MCLI_HOME"
    MCLI_DEBUG = "MCLI_DEBUG"
    MCLI_ENV = "MCLI_ENV"
    MCLI_AUTO_OPTIMIZE = "MCLI_AUTO_OPTIMIZE"
    MCLI_PLUGIN_PATH = "MCLI_PLUGIN_PATH"
    MCLI_INCLUDE_TEST_COMMANDS = "MCLI_INCLUDE_TEST_COMMANDS"
    MCLI_COMMAND = "MCLI_COMMAND"
    MCLI_SHOW_PERFORMANCE_SUMMARY = "MCLI_SHOW_PERFORMANCE_SUMMARY"
    MCLI_NOTEBOOK_EXECUTE = "MCLI_NOTEBOOK_EXECUTE"
    MCLI_SYNC_KEY = "MCLI_SYNC_KEY"  # Shared key for IPNS workflow sync

    # API Keys - OpenAI
    OPENAI_API_KEY = "OPENAI_API_KEY"
    OPENAI_ORG_ID = "OPENAI_ORG_ID"

    # API Keys - Anthropic
    ANTHROPIC_API_KEY = "ANTHROPIC_API_KEY"

    # API Keys - Trading/Finance
    ALPACA_API_KEY = "ALPACA_API_KEY"
    ALPACA_SECRET_KEY = "ALPACA_SECRET_KEY"
    ALPACA_BASE_URL = "ALPACA_BASE_URL"

    # API Keys - LSH (Local Service Handler)
    LSH_API_KEY = "LSH_API_KEY"
    LSH_API_URL = "LSH_API_URL"

    # API Keys - Supabase
    SUPABASE_URL = "SUPABASE_URL"
    SUPABASE_KEY = "SUPABASE_KEY"
    SUPABASE_ANON_KEY = "SUPABASE_ANON_KEY"
    SUPABASE_SERVICE_ROLE_KEY = "SUPABASE_SERVICE_ROLE_KEY"

    # System environment variables
    SHELL = "SHELL"
    EDITOR = "EDITOR"
    XDG_DATA_HOME = "XDG_DATA_HOME"
    PYTHONOPTIMIZE = "PYTHONOPTIMIZE"
    HOME = "HOME"
    PATH = "PATH"

    # Database
    DATABASE_URL = "DATABASE_URL"
    ASYNC_DATABASE_URL = "ASYNC_DATABASE_URL"

    # Shell completion
    COMPLETE = "_MCLI_COMPLETE"

    # CI/CD
    CI = "CI"
    GITHUB_ACTIONS = "GITHUB_ACTIONS"
    GITHUB_TOKEN = "GITHUB_TOKEN"

    # Python environment management.
    # Installers read this with os.getenv. They do not read Settings.
    # Settings defaults to false and would turn installs off.
    # Unset, true, 1, and yes install shell tools with no prompt.
    # 0, false, and no do not install without a yes.
    # On a non-TTY that is an error before the script.
    # On a TTY the confirm default is no, and no is the same error.
    MCLI_AUTO_INSTALL_DEPS = "MCLI_AUTO_INSTALL_DEPS"
    MCLI_USE_SYSTEM_PYTHON = "MCLI_USE_SYSTEM_PYTHON"  # Skip venv detection
    MCLI_VENV_PATH = "MCLI_VENV_PATH"  # Override venv path


__all__ = ["EnvVars"]
