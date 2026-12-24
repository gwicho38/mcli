"""Service lifecycle manager for mcli.

Handles starting, stopping, restarting services as background daemons with
PID file tracking and log capture.
"""

import json
import os
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

import psutil

from mcli.lib import file_lock
from mcli.lib.constants import DateFormats, ServiceDefaults, ServiceMessages
from mcli.lib.logger.logger import get_logger
from mcli.lib.paths import get_services_dir, get_services_logs_dir, get_services_pids_dir
from mcli.lib.services.config import ServiceConfig
from mcli.lib.services.health import (
    check_http_health,
    check_service_process,
    check_supervisor_process,
    get_process_create_time,
)
from mcli.lib.services.state import ServiceState, list_states, load_state, remove_state, save_state

logger = get_logger(__name__)


def _signal_process_group(pid: int, force: bool) -> None:
    """Stop the process group led by *pid* (POSIX) or the process tree (Windows).

    Windows has no process groups or ``os.killpg``; use psutil there.
    """
    if hasattr(os, "killpg"):
        os.killpg(os.getpgid(pid), signal.SIGKILL if force else signal.SIGTERM)
        return
    parent = psutil.Process(pid)
    for proc in [*parent.children(recursive=True), parent]:
        try:
            proc.kill() if force else proc.terminate()
        except psutil.NoSuchProcess:
            pass


class ServiceManager:
    """Manages service lifecycle (start/stop/restart) with PID tracking."""

    def _pid_file(self, name: str) -> Path:
        return get_services_pids_dir() / f"{name}.pid"

    def _stdout_log(self, name: str) -> Path:
        return get_services_logs_dir() / f"{name}.stdout.log"

    def _stderr_log(self, name: str) -> Path:
        return get_services_logs_dir() / f"{name}.stderr.log"

    def _read_pid(self, name: str) -> Optional[int]:
        pid_file = self._pid_file(name)
        if not pid_file.exists():
            return None
        try:
            return int(pid_file.read_text().strip())
        except (ValueError, OSError):
            return None

    def _write_pid(self, name: str, pid: int) -> None:
        self._pid_file(name).write_text(str(pid))

    def _remove_pid(self, name: str) -> None:
        pid_file = self._pid_file(name)
        if pid_file.exists():
            pid_file.unlink()

    @contextmanager
    def lock(self, name: str) -> Iterator[None]:
        """Hold the inter-process lock that guards a service's processes and state."""
        fd = os.open(get_services_pids_dir() / f"{name}.lock", os.O_RDWR | os.O_CREAT, 0o600)
        try:
            file_lock.lock(fd)
            try:
                yield
            finally:
                file_lock.unlock(fd)
        finally:
            os.close(fd)

    def is_active(self, name: str) -> bool:
        """Check that the service runs, or that a live supervisor is about to restart it."""
        state = load_state(name)
        pid = self._read_pid(name)
        if pid and check_service_process(state, pid):
            return True
        return check_supervisor_process(state)

    def mark_exited(self, state: ServiceState, status: str) -> None:
        """Record that the service process is gone. The caller holds the lock."""
        state.status = status
        state.pid = None
        state.stopped_at = datetime.now().strftime(DateFormats.ISO_8601)
        if status != "restarting":
            state.supervisor_pid = None
            state.supervisor_create_time = None
        save_state(state)
        self._remove_pid(state.name)

    def start_service(self, config: ServiceConfig) -> Optional[int]:
        """Start a service as a background daemon.

        With a restart policy, a detached supervisor process starts and owns it.

        Returns the PID of the started service process, or None on failure.
        """
        name = config.name

        # Check if already running
        if self.is_active(name):
            logger.warning(ServiceMessages.LOG_ALREADY_RUNNING.format(name=name))
            return None

        if not config.command:
            logger.error(f"No command configured for service {name}")
            return None

        if config.restart_policy != ServiceDefaults.RESTART_NEVER:
            try:
                return self._start_supervised(config)
            except (OSError, TypeError, ValueError) as e:
                logger.error(ServiceMessages.LOG_SUPERVISOR_FAILED.format(name=name, error=e))
                return None

        with self.lock(name):
            if self.is_active(name):
                return None
            process = self.spawn(config)
        return process.pid if process else None

    def _start_supervised(self, config: ServiceConfig) -> Optional[int]:
        """Start the detached supervisor and return the service PID that it reports."""
        name = config.name
        # stdin, not argv or a file: env values can be secrets
        request = json.dumps({"config": asdict(config), "cwd": os.getcwd()}).encode()
        options: dict[str, Any] = {"start_new_session": True}
        if sys.platform == "win32":
            options = {
                "creationflags": subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
            }

        with open(
            get_services_logs_dir() / (name + ServiceDefaults.SUPERVISOR_LOG_SUFFIX), "ab"
        ) as log:
            process = subprocess.Popen(
                [sys.executable, "-m", ServiceDefaults.SUPERVISOR_MODULE, name],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=log,
                # "-m" puts the working directory on sys.path. A file there must not shadow
                # a module, so start in an mcli directory; the supervisor changes to "cwd".
                cwd=get_services_dir(),
                **options,
            )

        def give_up() -> None:
            with self.lock(name):  # Never between the spawn of a child and its state record
                process.kill()

        timer = threading.Timer(ServiceDefaults.SUPERVISOR_START_TIMEOUT, give_up)
        timer.daemon = True
        timer.start()
        assert process.stdin is not None and process.stdout is not None
        try:
            try:
                process.stdin.write(request)
                process.stdin.close()
            except OSError:
                pass  # It died early; the empty reply below reports that
            reply = process.stdout.readline()
        finally:
            timer.cancel()
            process.stdout.close()

        pid = json.loads(reply)["pid"] if reply else None
        if pid is None:
            process.wait()
            logger.error(
                ServiceMessages.LOG_SUPERVISOR_FAILED.format(name=name, error=process.returncode)
            )
        return pid

    def spawn(
        self, config: ServiceConfig, supervised: bool = False, restart_count: int = 0
    ) -> Optional[subprocess.Popen]:
        """Spawn the service process and record it. The caller holds the lock.

        Args:
            config: The service to run.
            supervised: Record the current process as the supervisor.
            restart_count: Automatic restarts since the user started the service.
        """
        name = config.name
        state = ServiceState(
            name=name,
            restart_count=restart_count,
            config={
                "service_type": config.service_type,
                "restart_policy": config.restart_policy,
                "port": config.port,
                "host": config.host,
                "command": config.command,
                "health_check": config.health_check,
            },
        )
        if supervised:
            state.supervisor_pid = os.getpid()
            state.supervisor_create_time = get_process_create_time(os.getpid())

        # Prepare environment
        env = os.environ.copy()
        if config.env:
            env.update(config.env)

        try:
            with (
                open(self._stdout_log(name), "a") as stdout_handle,
                open(self._stderr_log(name), "a") as stderr_handle,
            ):
                process = subprocess.Popen(
                    (config.command or "").split(),
                    stdout=stdout_handle,
                    stderr=stderr_handle,
                    cwd=config.working_dir,
                    env=env,
                    start_new_session=True,
                )

            pid = process.pid
            self._write_pid(name, pid)

            # Save state
            state.status = "running"
            state.pid = pid
            state.started_at = datetime.now().strftime(DateFormats.ISO_8601)
            state.create_time = get_process_create_time(pid)
            save_state(state)

            logger.info(ServiceMessages.LOG_STARTED.format(name=name, pid=pid))
            return process

        except Exception as e:
            logger.error(f"Failed to start service {name}: {e}")
            # Record failure
            state.status = "failed"
            state.stopped_at = datetime.now().strftime(DateFormats.ISO_8601)
            save_state(state)
            return None

    def _stop_supervisor(self, state: Optional[ServiceState]) -> bool:
        """Kill the supervisor in *state*, if it is still ours. The caller holds the lock."""
        if state is None or not check_supervisor_process(state):
            return True
        try:
            psutil.Process(state.supervisor_pid).kill()
        except psutil.NoSuchProcess:
            return True
        except psutil.Error as e:
            logger.error(ServiceMessages.LOG_SUPERVISOR_STUCK.format(name=state.name, error=e))
            return False
        deadline = time.monotonic() + ServiceDefaults.SUPERVISOR_STOP_TIMEOUT
        while check_supervisor_process(state):
            if time.monotonic() > deadline:
                logger.error(
                    ServiceMessages.LOG_SUPERVISOR_STUCK.format(name=state.name, error="timeout")
                )
                return False
            time.sleep(0.02)
        return True

    def stop_service(self, name: str, timeout: int = ServiceDefaults.GRACEFUL_TIMEOUT) -> bool:
        """Stop a running service gracefully.

        The supervisor goes first, under the lock, so it cannot restart the service.
        """
        with self.lock(name):
            return self._stop_supervisor(load_state(name)) and self._stop_process(name, timeout)

    def _stop_process(self, name: str, timeout: int) -> bool:
        """Stop the service process and record it. The caller holds the lock."""
        pid = self._read_pid(name)
        state = load_state(name)
        if not pid or not check_service_process(state, pid):
            # Clean up stale state; a reused PID belongs to another process: signal nothing
            self._remove_pid(name)
            if state:
                self.mark_exited(state, "stopped")
            return True

        try:
            # SIGTERM for graceful shutdown
            _signal_process_group(pid, force=False)

            # Wait for process to exit
            proc = psutil.Process(pid)
            try:
                proc.wait(timeout=timeout)
            except psutil.TimeoutExpired:
                # Force kill
                _signal_process_group(pid, force=True)
                logger.warning(f"Force-killed service {name} after {timeout}s timeout")

        except (ProcessLookupError, psutil.NoSuchProcess):
            pass  # Already gone
        except Exception as e:
            logger.error(f"Error stopping service {name}: {e}")
            return False

        # Clean up
        self._remove_pid(name)
        if state:
            self.mark_exited(state, "stopped")

        logger.info(f"Stopped service {name}")
        return True

    def restart_service(self, config: ServiceConfig) -> Optional[int]:
        """Restart a service (stop then start)."""
        self.stop_service(config.name)
        return self.start_service(config)

    def get_service_status(self, name: str) -> dict[str, Any]:
        """Get current status of a service."""
        state = load_state(name)
        if not state:
            return {"name": name, "status": "unknown"}

        # Verify the PID is still alive
        if self._process_gone(state) and not check_supervisor_process(state):
            with self.lock(name):
                self._mark_stopped_if_stale(name)
            state = load_state(name) or state
        supervised = check_supervisor_process(state)
        if supervised and self._process_gone(state):
            # Restart gap: the supervisor owns the state, so report it and write nothing
            state.status = "restarting"
            state.pid = None

        return {
            "name": state.name,
            "status": state.status,
            "pid": state.pid,
            "started_at": state.started_at,
            "stopped_at": state.stopped_at,
            "restart_count": state.restart_count,
            "health_status": state.health_status,
            "supervisor_pid": state.supervisor_pid if supervised else None,
            "config": state.config or {},
        }

    @staticmethod
    def _process_gone(state: ServiceState) -> bool:
        """Check for a state that promises a service process that is not there."""
        if state.status == "restarting":
            return True
        return state.status == "running" and bool(state.pid) and not check_service_process(state)

    def _mark_stopped_if_stale(self, name: str) -> bool:
        """Mark a dead service without a supervisor stopped. The caller holds the lock."""
        state = load_state(name)
        if state is None or not self._process_gone(state) or check_supervisor_process(state):
            return False
        self.mark_exited(state, "stopped")
        return True

    def get_service_info(self, name: str) -> Optional[dict[str, Any]]:
        """Get detailed information about a service including process stats."""
        status = self.get_service_status(name)
        if status["status"] == "unknown":
            return None

        info = dict(status)

        # Add process stats if running
        if status["status"] == "running" and status["pid"]:
            try:
                proc = psutil.Process(status["pid"])
                info["cpu_percent"] = proc.cpu_percent()
                info["memory_mb"] = proc.memory_info().rss / (1024 * 1024)
                info["num_threads"] = proc.num_threads()
                if status["started_at"]:
                    started = datetime.strptime(status["started_at"], DateFormats.ISO_8601)
                    uptime = datetime.now() - started
                    info["uptime_seconds"] = int(uptime.total_seconds())
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass

        # Add log file paths
        info["stdout_log"] = str(self._stdout_log(name))
        info["stderr_log"] = str(self._stderr_log(name))

        return info

    def list_services(self) -> list[dict[str, Any]]:
        """List all known services with their status."""
        results = []
        for state in list_states():
            results.append(self.get_service_status(state.name))
        return results

    def cleanup_stale(self) -> int:
        """Remove state and PID files for services that are no longer running.

        Returns the number of stale services cleaned up.
        """
        count = 0
        for name in [state.name for state in list_states()]:
            with self.lock(name):
                if self._mark_stopped_if_stale(name):
                    count += 1
                    continue
                state = load_state(name)
                if state and state.status in ("stopped", "failed"):
                    # Clean up PID file if it exists
                    self._remove_pid(name)
        return count

    def get_logs(self, name: str, lines: int = ServiceDefaults.LOG_TAIL_LINES) -> dict[str, str]:
        """Get the last N lines of stdout/stderr logs for a service."""
        logs = {"stdout": "", "stderr": ""}

        stdout_path = self._stdout_log(name)
        if stdout_path.exists():
            content = stdout_path.read_text()
            if lines:
                content = "\n".join(content.splitlines()[-lines:])
            logs["stdout"] = content

        stderr_path = self._stderr_log(name)
        if stderr_path.exists():
            content = stderr_path.read_text()
            if lines:
                content = "\n".join(content.splitlines()[-lines:])
            logs["stderr"] = content

        return logs

    def run_foreground(self, config: ServiceConfig) -> int:
        """Run a service in the foreground (blocking).

        Returns the exit code of the process.
        """
        if not config.command:
            logger.error(f"No command configured for service {config.name}")
            return 1

        cmd_parts = config.command.split()
        env = os.environ.copy()
        if config.env:
            env.update(config.env)

        try:
            process = subprocess.Popen(
                cmd_parts,
                cwd=config.working_dir,
                env=env,
            )
            return process.wait()
        except KeyboardInterrupt:
            process.terminate()
            try:
                process.wait(timeout=ServiceDefaults.GRACEFUL_TIMEOUT)
            except subprocess.TimeoutExpired:
                process.kill()
            return 130  # Standard exit code for SIGINT

    def check_health(self, name: str) -> Optional[bool]:
        """Run health check for a service. Returns None if no health check configured."""
        state = load_state(name)
        if not state or not state.config:
            return None

        health_check = state.config.get("health_check")
        if not health_check:
            return None

        service_type = state.config.get("service_type", "daemon")
        host = state.config.get("host", ServiceDefaults.DEFAULT_HOST)
        port = state.config.get("port", ServiceDefaults.DEFAULT_PORT)

        if service_type == "http" and health_check.startswith("/"):
            result = check_http_health(host, port, health_check)
        else:
            # PID-based check as fallback
            result = check_service_process(state) if state.pid else False

        # Update state
        with self.lock(name):
            state = load_state(name) or state  # The supervisor may have changed it since
            state.last_health_check = datetime.now().strftime(DateFormats.ISO_8601)
            state.health_status = "healthy" if result else "unhealthy"
            save_state(state)

        return result
