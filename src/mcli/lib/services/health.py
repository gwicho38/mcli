"""Health check utilities for mcli services."""

import importlib
from datetime import datetime
from typing import TYPE_CHECKING, Optional

import psutil
import requests

from mcli.lib.constants import DateFormats, ServiceDefaults
from mcli.lib.logger.logger import get_logger

if TYPE_CHECKING:
    from mcli.lib.services.state import ServiceState

logger = get_logger(__name__)


def check_http_health(
    host: str,
    port: int,
    path: str = "/",
    timeout: int = ServiceDefaults.HEALTH_CHECK_TIMEOUT,
) -> bool:
    """Check service health via HTTP GET.

    Args:
        host: Service host.
        port: Service port.
        path: Health check path (e.g., "/health").
        timeout: Request timeout in seconds.

    Returns:
        True if the service responds with 2xx status.
    """
    url = f"http://{host}:{port}{path}"
    try:
        resp = requests.get(url, timeout=timeout)
        return 200 <= resp.status_code < 300
    except Exception as e:
        logger.debug(f"HTTP health check failed for {url}: {e}")
        return False


def check_callable_health(callable_ref: str) -> bool:
    """Check service health by calling a Python function.

    Args:
        callable_ref: Dotted path to a callable (e.g., "mymod.health.check").

    Returns:
        True if the callable returns truthy.
    """
    try:
        module_path, func_name = callable_ref.rsplit(".", 1)
        module = importlib.import_module(module_path)
        func = getattr(module, func_name)
        return bool(func())
    except Exception as e:
        logger.debug(f"Callable health check failed for {callable_ref}: {e}")
        return False


def check_pid_alive(pid: int) -> bool:
    """Check if a process with the given PID is alive.

    Args:
        pid: Process ID to check.

    Returns:
        True if the process exists and is running.
    """
    if pid is None:
        return False
    try:
        return psutil.pid_exists(pid) and psutil.Process(pid).status() != "zombie"
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        return False


def get_process_create_time(pid: Optional[int]) -> Optional[float]:
    """Return the psutil creation time of *pid*, or None if it cannot be read."""
    if pid is None:
        return None
    try:
        return psutil.Process(pid).create_time()
    except psutil.Error:
        return None


def check_process_identity(
    pid: Optional[int],
    create_time: Optional[float] = None,
    started_at: Optional[str] = None,
) -> bool:
    """Check that *pid* is alive and is still the process mcli started.

    An operating system reuses PIDs, so a live PID alone does not prove identity.
    With a recorded *create_time*, the live process must have the same creation time
    within ``ServiceDefaults.CREATE_TIME_TOLERANCE`` seconds. A state written before
    create_time was recorded has only *started_at*: a process created more than
    ``ServiceDefaults.LEGACY_START_GRACE`` seconds after it is a different process.
    With neither, this is the plain alive check.

    Args:
        pid: Process ID to check.
        create_time: psutil create_time() recorded when the service started.
        started_at: Wall-clock start time (``DateFormats.ISO_8601``, local time).

    Returns:
        True if the process is alive and matches the recorded identity.
    """
    if not check_pid_alive(pid):
        return False
    if create_time is None and not started_at:
        return True

    actual = get_process_create_time(pid)
    if actual is None:
        return False
    if create_time is not None:
        return abs(actual - create_time) < ServiceDefaults.CREATE_TIME_TOLERANCE

    try:
        started = datetime.strptime(started_at, DateFormats.ISO_8601).timestamp()
    except (TypeError, ValueError):
        return True
    return actual <= started + ServiceDefaults.LEGACY_START_GRACE


def check_service_process(state: Optional["ServiceState"], pid: Optional[int] = None) -> bool:
    """Check that *pid* (default ``state.pid``) is alive and is the process in *state*.

    The recorded identity (create time, start time) applies even when *state* no
    longer tracks *pid* (a status check clears ``state.pid``), because the PID file and
    the identity are written by the same start. Without a state only liveness is checked.
    """
    if state is None:
        return check_process_identity(pid)
    if pid is None:
        pid = state.pid
    return check_process_identity(pid, state.create_time, state.started_at)


def check_supervisor_process(state: Optional["ServiceState"]) -> bool:
    """Check that the supervisor recorded in *state* is alive and is still that process."""
    if state is None or state.supervisor_pid is None or state.supervisor_create_time is None:
        return False
    return check_process_identity(state.supervisor_pid, state.supervisor_create_time)
