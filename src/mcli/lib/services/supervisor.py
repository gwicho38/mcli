"""Restart policy supervisor for mcli services.

``mcli services start --restart on-failure|always`` runs this module as a detached
process (``python -m mcli.lib.services.supervisor NAME``). It starts the service as its
own child, waits for the exit code and applies the restart policy, so it keeps working
after the CLI process ends.

The service config arrives as JSON on stdin, because ``ps`` shows a command line and the
config can hold secrets in ``env``. One JSON line on stdout tells the CLI the child PID.
"""

import json
import os
import sys
import time
from typing import Callable, Optional

from mcli.lib.constants import EnvVars, ServiceDefaults, ServiceMessages
from mcli.lib.logger.logger import get_logger
from mcli.lib.services.config import ServiceConfig
from mcli.lib.services.manager import ServiceManager
from mcli.lib.services.state import ServiceState, load_state

logger = get_logger(__name__)


def should_restart(policy: str, exit_code: Optional[int]) -> bool:
    """Apply the restart policy. *exit_code* is None when the command did not start."""
    if policy == ServiceDefaults.RESTART_ALWAYS:
        return True
    return policy == ServiceDefaults.RESTART_ON_FAILURE and exit_code != 0


def restart_delay() -> float:
    """Seconds to wait before a restart."""
    try:
        delay = float(os.environ.get(EnvVars.MCLI_SERVICE_RESTART_DELAY, ""))
    except ValueError:
        return ServiceDefaults.RESTART_DELAY
    return delay if delay >= 0 else ServiceDefaults.RESTART_DELAY


def _owned(state: Optional[ServiceState]) -> bool:
    """Check that this process is still the recorded supervisor."""
    return state is not None and state.supervisor_pid == os.getpid()


def supervise(config: ServiceConfig, on_started: Callable[[Optional[int]], None]) -> None:
    """Start the service, then restart it until the policy or the restart limit ends it.

    Every spawn and state change happens under the service lock. ``stop`` takes the same
    lock before it kills this process, so it never misses a child that was just started.

    Args:
        config: The service to run.
        on_started: Called once with the first child PID, or None if nothing was started.
    """
    name = config.name
    manager = ServiceManager()

    with manager.lock(name):
        process = None if manager.is_active(name) else manager.spawn(config, supervised=True)
        if process is None:
            state = load_state(name)
            if state is not None and _owned(state):
                manager.mark_exited(state, "failed")
    on_started(process.pid if process else None)
    if process is None:
        return

    restart_count = 0
    restart_times: list[float] = []
    while True:
        exit_code = process.wait() if process else None

        with manager.lock(name):
            state = load_state(name)
            if state is None or not _owned(state):
                return
            if not should_restart(config.restart_policy, exit_code):
                logger.info(ServiceMessages.LOG_NOT_RESTARTING.format(name=name, code=exit_code))
                manager.mark_exited(state, "stopped")
                return

            now = time.monotonic()
            window = ServiceDefaults.RESTART_WINDOW
            restart_times = [t for t in restart_times if now - t < window]
            if len(restart_times) >= ServiceDefaults.MAX_RESTART_ATTEMPTS:
                logger.error(
                    ServiceMessages.LOG_MAX_RESTARTS.format(
                        name=name, max=ServiceDefaults.MAX_RESTART_ATTEMPTS, window=window
                    )
                )
                manager.mark_exited(state, "failed")
                return
            restart_times.append(now)
            manager.mark_exited(state, "restarting")

        logger.info(
            ServiceMessages.LOG_RESTARTING.format(
                name=name,
                code=exit_code,
                attempt=len(restart_times),
                max=ServiceDefaults.MAX_RESTART_ATTEMPTS,
            )
        )
        time.sleep(restart_delay())

        with manager.lock(name):
            if not _owned(load_state(name)):
                return
            process = manager.spawn(config, supervised=True, restart_count=restart_count + 1)
            if process:
                restart_count += 1


def main() -> None:
    """Process entry point. See the module docstring for the protocol."""
    request = json.loads(sys.stdin.buffer.read())
    os.chdir(request["cwd"])

    # Keep a private copy of the reply pipe, then point stdin and stdout at the null
    # device: neither this process nor the service may hold the caller's pipes open.
    reply_fd = os.dup(1)
    null_fd = os.open(os.devnull, os.O_RDWR)
    os.dup2(null_fd, 0)
    os.dup2(null_fd, 1)
    os.close(null_fd)

    def reply(pid: Optional[int]) -> None:
        try:
            os.write(reply_fd, json.dumps({"pid": pid}).encode() + b"\n")
        except OSError:
            pass  # The CLI was interrupted; the state file has the PID
        finally:
            os.close(reply_fd)

    supervise(ServiceConfig(**request["config"]), reply)


if __name__ == "__main__":
    main()
