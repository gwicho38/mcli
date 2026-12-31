"""Tests for ServiceManager process lifecycle."""

import os
import sys
import time
from unittest.mock import MagicMock, patch

import pytest

from mcli.lib.services.config import ServiceConfig
from mcli.lib.services.manager import ServiceManager
from mcli.lib.services.state import ServiceState, load_state, save_state


@pytest.fixture
def svc_dirs(tmp_path, monkeypatch):
    """Override service directories to temp locations."""
    pids = tmp_path / "pids"
    pids.mkdir()
    logs = tmp_path / "logs"
    logs.mkdir()
    state = tmp_path / "state"
    state.mkdir()

    monkeypatch.setattr("mcli.lib.services.manager.get_services_pids_dir", lambda: pids)
    monkeypatch.setattr("mcli.lib.services.manager.get_services_logs_dir", lambda: logs)
    monkeypatch.setattr("mcli.lib.services.state.get_services_state_dir", lambda: state)

    return {"pids": pids, "logs": logs, "state": state}


@pytest.fixture
def mgr(svc_dirs):
    return ServiceManager()


class TestServiceManagerStart:
    @patch("mcli.lib.services.manager.subprocess.Popen")
    @patch("mcli.lib.services.manager.check_service_process", return_value=False)
    def test_start_service(self, mock_alive, mock_popen, mgr, svc_dirs):
        mock_process = MagicMock()
        mock_process.pid = 42
        mock_popen.return_value = mock_process

        config = ServiceConfig(name="test-svc", command="echo hello")
        pid = mgr.start_service(config)

        assert pid == 42
        assert (svc_dirs["pids"] / "test-svc.pid").read_text() == "42"

        state = load_state("test-svc")
        assert state is not None
        assert state.status == "running"
        assert state.pid == 42

    @patch("mcli.lib.services.manager.check_service_process", return_value=True)
    def test_start_already_running(self, mock_alive, mgr, svc_dirs):
        # Write a PID file simulating a running service
        (svc_dirs["pids"] / "running-svc.pid").write_text("100")

        config = ServiceConfig(name="running-svc", command="echo hi")
        pid = mgr.start_service(config)
        assert pid is None  # Should not start

    def test_start_no_command(self, mgr):
        config = ServiceConfig(name="no-cmd")
        pid = mgr.start_service(config)
        assert pid is None


class TestServiceCommand:
    def test_quoted_arguments_reach_background_service(self, mgr, svc_dirs):
        command = f'"{sys.executable}" -c "import sys; print(sys.argv[1])" "a path with spaces"'
        config = ServiceConfig(name="quoted", command=command)
        assert mgr.start_service(config) is not None
        output = svc_dirs["logs"] / "quoted.stdout.log"
        deadline = time.monotonic() + 5
        while not output.read_text() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert output.read_text().strip() == "a path with spaces"

    def test_quoted_arguments_reach_foreground_service(self, mgr, capfd):
        command = f'"{sys.executable}" -c "import sys; print(sys.argv[1])" "a path with spaces"'
        assert mgr.run_foreground(ServiceConfig(name="quoted", command=command)) == 0
        assert "a path with spaces" in capfd.readouterr().out

    @pytest.mark.skipif(os.name == "nt", reason="Windows parses the raw command in the child")
    @patch("mcli.lib.services.manager.subprocess.Popen")
    def test_invalid_command_is_not_started(self, popen, mgr):
        for command in ("echo 'unclosed", "   "):
            config = ServiceConfig(name="invalid", command=command)
            assert mgr.start_service(config) is None
            assert mgr.run_foreground(config) == 1
        popen.assert_not_called()


class TestServiceManagerStop:
    @patch("mcli.lib.services.manager.psutil.Process")
    @patch("mcli.lib.services.manager.os.killpg", create=True)
    @patch("mcli.lib.services.manager.os.getpgid", return_value=42, create=True)
    @patch("mcli.lib.services.manager.check_service_process", return_value=True)
    def test_stop_service(self, mock_alive, mock_getpgid, mock_killpg, mock_proc, mgr, svc_dirs):
        # Setup running state
        (svc_dirs["pids"] / "svc.pid").write_text("42")
        save_state(ServiceState(name="svc", status="running", pid=42))

        mock_proc.return_value.wait.return_value = None

        result = mgr.stop_service("svc")
        assert result is True
        assert not (svc_dirs["pids"] / "svc.pid").exists()

        state = load_state("svc")
        assert state.status == "stopped"
        assert state.pid is None

    @patch("mcli.lib.services.manager.check_service_process", return_value=False)
    def test_stop_already_stopped(self, mock_alive, mgr, svc_dirs):
        save_state(ServiceState(name="dead", status="running", pid=99))
        result = mgr.stop_service("dead")
        assert result is True


class TestServiceManagerStatus:
    def test_status_unknown(self, mgr, svc_dirs):
        status = mgr.get_service_status("nonexistent")
        assert status["status"] == "unknown"

    @patch("mcli.lib.services.manager.check_service_process", return_value=True)
    def test_status_running(self, mock_alive, mgr, svc_dirs):
        save_state(ServiceState(name="alive", status="running", pid=100))
        status = mgr.get_service_status("alive")
        assert status["status"] == "running"
        assert status["pid"] == 100

    @patch("mcli.lib.services.manager.check_service_process", return_value=False)
    def test_status_stale_pid(self, mock_alive, mgr, svc_dirs):
        save_state(ServiceState(name="stale", status="running", pid=9999))
        status = mgr.get_service_status("stale")
        assert status["status"] == "stopped"
        assert status["pid"] is None


class TestServiceManagerLogs:
    def test_get_logs(self, mgr, svc_dirs):
        (svc_dirs["logs"] / "svc.stdout.log").write_text("line1\nline2\nline3\n")
        (svc_dirs["logs"] / "svc.stderr.log").write_text("err1\n")

        logs = mgr.get_logs("svc", lines=2)
        assert "line2" in logs["stdout"]
        assert "line3" in logs["stdout"]
        assert "err1" in logs["stderr"]

    def test_get_logs_missing(self, mgr, svc_dirs):
        logs = mgr.get_logs("nope")
        assert logs["stdout"] == ""
        assert logs["stderr"] == ""


class TestServiceManagerCleanup:
    @patch("mcli.lib.services.manager.check_service_process", return_value=False)
    def test_cleanup_stale(self, mock_alive, mgr, svc_dirs):
        save_state(ServiceState(name="dead1", status="running", pid=111))
        save_state(ServiceState(name="dead2", status="running", pid=222))
        save_state(ServiceState(name="stopped", status="stopped"))

        (svc_dirs["pids"] / "dead1.pid").write_text("111")
        (svc_dirs["pids"] / "dead2.pid").write_text("222")

        count = mgr.cleanup_stale()
        assert count == 2

        state1 = load_state("dead1")
        assert state1.status == "stopped"

    def test_cleanup_nothing(self, mgr, svc_dirs):
        count = mgr.cleanup_stale()
        assert count == 0


class TestSignalProcessGroup:
    def test_without_killpg_terminates_process_tree(self, monkeypatch):
        """Windows has no os.killpg: stop the child processes, then the parent."""
        from unittest.mock import MagicMock

        from mcli.lib.services import manager

        monkeypatch.delattr(manager.os, "killpg", raising=False)
        child, parent = MagicMock(), MagicMock()
        parent.children.return_value = [child]
        monkeypatch.setattr(manager.psutil, "Process", lambda pid: parent)

        manager._signal_process_group(42, force=False)
        child.terminate.assert_called_once()
        parent.terminate.assert_called_once()

        manager._signal_process_group(42, force=True)
        child.kill.assert_called_once()
        parent.kill.assert_called_once()


def _spawn_sleeper():
    """Spawn a real, unrelated child in its own session so no test can signal pytest."""
    import subprocess
    import sys

    return subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(120)"],
        start_new_session=True,
    )


@pytest.fixture
def sleeper():
    import psutil

    proc = _spawn_sleeper()
    yield proc, psutil.Process(proc.pid).create_time()
    if proc.poll() is None:
        proc.kill()
    proc.wait(timeout=10)


def _save_running(svc_dirs, name, pid, **fields):
    (svc_dirs["pids"] / f"{name}.pid").write_text(str(pid))
    save_state(ServiceState(name=name, status="running", pid=pid, **fields))


class TestPidReuse:
    """A PID reused by an unrelated process must never be treated as the service (#283)."""

    def test_stop_spares_process_with_different_create_time(self, mgr, svc_dirs, sleeper):
        proc, create_time = sleeper
        _save_running(svc_dirs, "stale", proc.pid, create_time=create_time - 100)

        assert mgr.stop_service("stale", timeout=1) is True

        assert proc.poll() is None, "unrelated process was signaled"
        state = load_state("stale")
        assert state.status == "stopped"
        assert state.pid is None
        assert not (svc_dirs["pids"] / "stale.pid").exists()

    def test_status_reports_stopped_for_reused_pid(self, mgr, svc_dirs, sleeper):
        proc, create_time = sleeper
        _save_running(svc_dirs, "stale", proc.pid, create_time=create_time - 100)

        assert mgr.get_service_status("stale")["status"] == "stopped"
        assert proc.poll() is None

    def test_cleanup_stale_counts_reused_pid(self, mgr, svc_dirs, sleeper):
        proc, create_time = sleeper
        _save_running(svc_dirs, "stale", proc.pid, create_time=create_time - 100)

        assert mgr.cleanup_stale() == 1
        assert proc.poll() is None

    @patch("mcli.lib.services.manager.subprocess.Popen")
    def test_start_ignores_reused_pid(self, mock_popen, mgr, svc_dirs, sleeper):
        proc, create_time = sleeper
        _save_running(svc_dirs, "stale", proc.pid, create_time=create_time - 100)
        mock_popen.return_value = MagicMock(pid=proc.pid + 100000)

        pid = mgr.start_service(ServiceConfig(name="stale", command="echo hi"))

        assert pid == proc.pid + 100000
        assert proc.poll() is None

    def test_stop_kills_own_process(self, mgr, svc_dirs, sleeper):
        proc, create_time = sleeper
        _save_running(svc_dirs, "own", proc.pid, create_time=create_time)

        assert mgr.stop_service("own", timeout=5) is True

        proc.wait(timeout=10)
        assert load_state("own").status == "stopped"

    def test_create_time_within_tolerance_is_same_process(self, mgr, svc_dirs, sleeper):
        proc, create_time = sleeper
        _save_running(svc_dirs, "own", proc.pid, create_time=create_time + 1.5)

        assert mgr.get_service_status("own")["status"] == "running"
        assert mgr.stop_service("own", timeout=5) is True
        proc.wait(timeout=10)

    def test_legacy_state_without_create_time_still_stops(self, mgr, svc_dirs, sleeper):
        import json
        from datetime import datetime

        from mcli.lib.constants import DateFormats

        proc, _ = sleeper
        (svc_dirs["pids"] / "old.pid").write_text(str(proc.pid))
        legacy = {
            "name": "old",
            "status": "running",
            "pid": proc.pid,
            "started_at": datetime.now().strftime(DateFormats.ISO_8601),
            "stopped_at": None,
            "restart_count": 0,
            "last_health_check": None,
            "health_status": None,
            "config": {},
        }
        (svc_dirs["state"] / "old.json").write_text(json.dumps(legacy))

        state = load_state("old")
        assert state is not None
        assert state.create_time is None
        assert mgr.stop_service("old", timeout=5) is True
        proc.wait(timeout=10)

    def test_legacy_state_started_long_before_process_is_spared(self, mgr, svc_dirs, sleeper):
        from datetime import datetime, timedelta

        from mcli.lib.constants import DateFormats

        proc, _ = sleeper
        started = (datetime.now() - timedelta(hours=1)).strftime(DateFormats.ISO_8601)
        _save_running(svc_dirs, "old", proc.pid, started_at=started)

        assert mgr.stop_service("old", timeout=1) is True
        assert proc.poll() is None

    @patch("mcli.lib.services.manager.subprocess.Popen")
    def test_start_records_create_time(self, mock_popen, mgr, svc_dirs, sleeper):
        proc, create_time = sleeper
        mock_popen.return_value = MagicMock(pid=proc.pid)

        mgr.start_service(ServiceConfig(name="rec", command="echo hi"))

        assert load_state("rec").create_time == pytest.approx(create_time)

    def test_stop_after_status_spares_reused_pid(self, mgr, svc_dirs, sleeper):
        # `services list` marks the service stopped and clears state.pid; the PID file
        # must not let a later `services stop` signal the process that reused the PID.
        proc, create_time = sleeper
        _save_running(svc_dirs, "stale", proc.pid, create_time=create_time - 100)

        assert mgr.get_service_status("stale")["status"] == "stopped"
        assert mgr.stop_service("stale", timeout=1) is True

        assert proc.poll() is None, "unrelated process was signaled"
        assert not (svc_dirs["pids"] / "stale.pid").exists()

    @patch("mcli.lib.services.manager.subprocess.Popen")
    def test_start_after_status_ignores_reused_pid(self, mock_popen, mgr, svc_dirs, sleeper):
        proc, create_time = sleeper
        _save_running(svc_dirs, "stale", proc.pid, create_time=create_time - 100)
        mock_popen.return_value = MagicMock(pid=proc.pid + 100000)

        assert mgr.get_service_status("stale")["status"] == "stopped"
        assert (
            mgr.start_service(ServiceConfig(name="stale", command="echo hi")) == proc.pid + 100000
        )
