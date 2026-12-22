"""Shared IPFS utility functions for mcli.

Provides detection, status, and diagnostic helpers used by both
``mcli sync`` and ``mcli self ipfs`` command groups.
"""

import json
import platform
import shutil
import signal
import socket
import subprocess
import sys
import time
from enum import Enum
from pathlib import Path
from typing import Optional

import psutil
import requests

from mcli.lib.constants import FileNames, IpfsDefaults, IpfsMessages
from mcli.lib.logger.logger import get_logger
from mcli.lib.paths import get_data_dir

logger = get_logger(__name__)


def ipfs_installed() -> bool:
    """Check if the ``ipfs`` binary is on PATH."""
    return shutil.which("ipfs") is not None


def ipfs_version() -> Optional[str]:
    """Return the IPFS version string, or *None* if unavailable."""
    try:
        result = subprocess.run(
            ["ipfs", "version"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if result.returncode == 0:
            return result.stdout.strip()
    except Exception:
        pass
    return None


def ipfs_initialized() -> bool:
    """Return *True* when ``~/.ipfs/config`` exists."""
    ipfs_dir = Path.home() / ".ipfs"
    return ipfs_dir.exists() and (ipfs_dir / "config").exists()


def ipfs_daemon_running() -> bool:
    """Ping the local IPFS API to check if the daemon is up."""
    try:
        response = requests.post("http://127.0.0.1:5001/api/v0/id", timeout=2)
        return response.status_code == 200
    except Exception:
        return False


def ipfs_peer_count() -> Optional[int]:
    """Return the number of connected swarm peers, or *None*."""
    try:
        response = requests.post("http://127.0.0.1:5001/api/v0/swarm/peers", timeout=5)
        if response.status_code == 200:
            data = response.json()
            peers = data.get("Peers") or []
            return len(peers)
    except Exception:
        pass
    return None


def ipfs_id_info() -> Optional[dict]:
    """Return the node identity dict from the ``/api/v0/id`` endpoint."""
    try:
        response = requests.post("http://127.0.0.1:5001/api/v0/id", timeout=5)
        if response.status_code == 200:
            return response.json()
    except Exception:
        pass
    return None


def ipfs_config_get(key: str) -> Optional[str]:
    """Read a single IPFS config value via ``ipfs config``."""
    try:
        result = subprocess.run(
            ["ipfs", "config", key],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if result.returncode == 0:
            return result.stdout.strip()
    except Exception:
        pass
    return None


def ipfs_repo_stat() -> Optional[dict]:
    """Return IPFS repo statistics or *None*."""
    try:
        response = requests.post("http://127.0.0.1:5001/api/v0/repo/stat", timeout=5)
        if response.status_code == 200:
            return response.json()
    except Exception:
        pass
    return None


def detect_platform() -> tuple:
    """Return ``(os_name, arch)`` — e.g. ``('darwin', 'arm64')``."""
    import sys as _sys

    os_name = _sys.platform  # 'darwin', 'linux', 'win32'
    arch = platform.machine()  # 'arm64', 'x86_64', 'AMD64'
    return (os_name, arch)


def check_port_available(port: int, host: str = "127.0.0.1") -> bool:
    """Return *True* when *port* is not in use."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.settimeout(1)
            result = s.connect_ex((host, port))
            return result != 0  # 0 means connected → port in use
    except Exception:
        return True  # assume available on error


def which_package_manager() -> Optional[str]:
    """Detect the first available package manager.

    Returns one of ``brew``, ``apt-get``, ``dnf``, ``winget``, ``choco``,
    or *None*.
    """
    for pm in ("brew", "apt-get", "dnf", "winget", "choco"):
        if shutil.which(pm) is not None:
            return pm
    return None


def validate_ipfs_config() -> bool:
    """Return *True* if ``~/.ipfs/config`` is valid JSON."""
    config_path = Path.home() / ".ipfs" / "config"
    if not config_path.exists():
        return False
    try:
        with open(config_path) as f:
            json.load(f)
        return True
    except (json.JSONDecodeError, OSError):
        return False


def ensure_daemon_running() -> bool:
    """Ensure an IPFS daemon is running, starting one if needed.

    Reuses any existing daemon on port 5001 (including one started by lsh).
    If no daemon is running, attempts to install (with consent), initialize,
    and start one.

    Returns True if a daemon is available, False otherwise.
    """
    # Already running? (Could be mcli's or lsh's daemon — doesn't matter)
    if ipfs_daemon_running():
        logger.info("Reusing existing IPFS daemon on port 5001")
        return True

    # Not installed?
    if not ipfs_installed():
        if not sys.stdin.isatty():
            logger.warning("IPFS not installed and non-interactive — cannot auto-install")
            return False

        pm = which_package_manager()
        if not pm:
            logger.error("IPFS not installed and no package manager found")
            return False

        try:
            answer = input("IPFS (Kubo) is required for sync. Install now? [Y/n] ")
        except EOFError:
            return False

        if answer.strip().lower() in ("", "y", "yes"):
            cmd = IpfsDefaults.INSTALL_COMMANDS.get(pm)
            if cmd:
                result = subprocess.run(cmd, capture_output=False)
                if result.returncode != 0 or not ipfs_installed():
                    logger.error("Failed to install IPFS")
                    return False
                logger.info("IPFS installed successfully")
            else:
                return False
        else:
            return False

    # Initialize if needed
    if not ipfs_initialized():
        init_result = subprocess.run(
            ["ipfs", "init"],
            capture_output=True,
            text=True,
        )
        if init_result.returncode != 0:
            logger.error(f"Failed to initialize IPFS: {init_result.stderr.strip()}")
            return False
        logger.info("IPFS repository initialized")

    state, pid = start_daemon()
    if state is DaemonStart.READY:
        logger.info(IpfsMessages.DAEMON_STARTED_LOG, pid)
        return True
    if state is DaemonStart.EXITED:
        logger.error(IpfsMessages.DAEMON_EXITED)
    else:
        logger.error(IpfsMessages.DAEMON_START_TIMEOUT_LOG)
    return False


class DaemonStart(Enum):
    """Result of starting the daemon in the background."""

    READY = "ready"
    STARTING = "starting"  # alive, but the API does not answer yet
    EXITED = "exited"


class DaemonStop(Enum):
    """Result of stopping the daemon."""

    STOPPED = "stopped"
    NOT_RUNNING = "not_running"
    NOT_MANAGED = "not_managed"  # running, but mcli did not start it
    TIMEOUT = "timeout"


def _pid_file() -> Path:
    return get_data_dir() / FileNames.IPFS_DAEMON_PID


def _spawn_daemon() -> subprocess.Popen:
    # start_new_session is POSIX-only (#190).
    if sys.platform == "win32":
        return subprocess.Popen(
            IpfsDefaults.DAEMON_COMMAND,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NEW_PROCESS_GROUP,
        )
    return subprocess.Popen(
        IpfsDefaults.DAEMON_COMMAND,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )


def start_daemon() -> tuple[DaemonStart, int]:
    """Start ``ipfs daemon`` in the background and wait until its API answers.

    The daemon outlives this process on purpose: later ``mcli sync`` calls reuse
    it. Its PID is recorded so that ``stop_daemon`` can stop it. If a tracked
    daemon is still starting, wait for that one: a second daemon cannot get the
    repo lock.
    """
    tracked = _tracked_daemon()
    process = _spawn_daemon() if tracked is None else None
    pid = process.pid if process is not None else tracked.pid
    # Record it before the wait: a signal can end mcli during the wait.
    _pid_file().write_text(str(pid))

    interval = IpfsDefaults.DAEMON_POLL_INTERVAL_MS / 1000.0
    for _ in range(int(IpfsDefaults.DAEMON_STARTUP_TIMEOUT / interval)):
        time.sleep(interval)
        exited = process.poll() is not None if process is not None else _tracked_daemon() is None
        if exited:
            # Another mcli may have recorded its own live daemon since.
            if _tracked_daemon() is None:
                _pid_file().unlink(missing_ok=True)
            return DaemonStart.EXITED, pid
        if ipfs_daemon_running():
            # Two starts at once: the daemon that got the repo lock wins the record.
            _pid_file().write_text(str(pid))
            return DaemonStart.READY, pid
    return DaemonStart.STARTING, pid


def _tracked_daemon() -> Optional[psutil.Process]:
    """Return the daemon mcli started, or *None*.

    The PID file can outlive the daemon and the OS can reuse the PID, so the
    process must also look like ``ipfs daemon``.
    """
    try:
        process = psutil.Process(int(_pid_file().read_text().strip()))
        cmdline = process.cmdline()
    except (OSError, ValueError, psutil.Error):
        return None
    binary, subcommand = IpfsDefaults.DAEMON_COMMAND
    # An interpreter comes first when ``ipfs`` is a wrapper script.
    is_ipfs = any(Path(arg).stem == binary for arg in cmdline[:2])
    return process if is_ipfs and subcommand in cmdline else None


def stop_daemon() -> DaemonStop:
    """Stop the daemon mcli started. Never signal a process mcli did not start."""
    process = _tracked_daemon()
    if process is None:
        _pid_file().unlink(missing_ok=True)
        return DaemonStop.NOT_MANAGED if ipfs_daemon_running() else DaemonStop.NOT_RUNNING
    try:
        # A wrapper script does not pass SIGTERM on, so signal its children too.
        processes = [process, *process.children(recursive=True)]
    except psutil.NoSuchProcess:
        processes = []
    for proc in processes:
        try:
            proc.terminate()
        except psutil.NoSuchProcess:
            pass
        except psutil.AccessDenied:
            return DaemonStop.NOT_MANAGED
    _, alive = psutil.wait_procs(processes, timeout=IpfsDefaults.DAEMON_STOP_TIMEOUT)
    if alive:
        # No SIGKILL: Kubo may still be flushing its datastore.
        return DaemonStop.TIMEOUT
    _pid_file().unlink(missing_ok=True)
    return DaemonStop.STOPPED


def run_daemon_foreground() -> int:
    """Run ``ipfs daemon`` until it exits and return its exit code.

    SIGTERM is forwarded, so stopping mcli does not orphan the daemon. Ctrl+C
    reaches the daemon directly from the terminal; keep waiting while it shuts down.
    """
    process: Optional[subprocess.Popen] = None
    stop_requested = False

    def forward(signum, frame):
        nonlocal stop_requested
        if process is None:
            stop_requested = True
        else:
            process.terminate()

    # Install the handler first: SIGTERM can arrive before Popen returns.
    previous = signal.signal(signal.SIGTERM, forward)
    try:
        process = subprocess.Popen(IpfsDefaults.DAEMON_COMMAND)
        if stop_requested:
            process.terminate()
        while True:
            try:
                return process.wait()
            except KeyboardInterrupt:
                continue
    finally:
        signal.signal(signal.SIGTERM, previous)
