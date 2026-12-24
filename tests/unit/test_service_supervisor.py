"""Tests for the detached service supervisor (#238).

These tests start real processes in a temporary MCLI_HOME. The ``home`` fixture stops
everything that a test leaves behind.
"""

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import psutil
import pytest

from mcli.lib.constants import ServiceDefaults
from mcli.lib.services import state as state_module
from mcli.lib.services.config import ServiceConfig
from mcli.lib.services.manager import ServiceManager
from mcli.lib.services.state import ServiceState, list_states, load_state, save_state

WAIT = 60  # Generous: the machine that runs the suite can be heavily loaded
LONG_DELAY = "300"  # Keeps a service in its restart gap for the whole test


def _wait_for(condition, what):
    deadline = time.monotonic() + WAIT
    while time.monotonic() < deadline:
        value = condition()
        if value:
            return value
        time.sleep(0.05)
    pytest.fail(f"timed out waiting for {what}")


def _gone(pid):
    try:
        return psutil.Process(pid).status() == psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return True


def _state_when(name, **expected):
    def check():
        state = load_state(name)
        if state and all(getattr(state, key) == value for key, value in expected.items()):
            return state
        return None

    return _wait_for(check, f"{name} to have {expected}")


def _supervisors(home):
    """PIDs of the live supervisors whose working directory was this test's home."""
    found = []
    for proc in psutil.process_iter(["cmdline"]):
        cmdline = proc.info["cmdline"] or []
        if ServiceDefaults.SUPERVISOR_MODULE in cmdline and not _gone(proc.pid):
            try:
                if proc.environ().get("MCLI_HOME") == str(home):
                    found.append(proc.pid)
            except psutil.Error:
                pass
    return found


@pytest.fixture
def home(tmp_path, monkeypatch):
    path = tmp_path / "mcli-home"
    monkeypatch.setenv("MCLI_HOME", str(path))
    monkeypatch.setenv("MCLI_SERVICE_RESTART_DELAY", "0.1")
    # A supervisor is killed with SIGKILL: do not let it leave partial coverage data.
    for key in list(os.environ):
        if key.startswith(("COV_CORE_", "COVERAGE_")):
            monkeypatch.delenv(key)
    monkeypatch.chdir(tmp_path)
    yield path
    manager = ServiceManager()
    for state in list_states():
        manager.stop_service(state.name, timeout=5)


def _script(tmp_path, body):
    path = tmp_path / "service.py"
    path.write_text(body)
    return f"{sys.executable} -I -S {path}"


@pytest.fixture
def sleeper(tmp_path):
    return _script(tmp_path, "import time\ntime.sleep(600)\n")


def _cli(*args):
    """Run the real CLI. Capturing output also proves that nothing keeps the pipes open."""
    return subprocess.run(
        [sys.executable, "-m", "mcli", "services", *args],
        capture_output=True,
        text=True,
        timeout=WAIT * 2,
    )


class TestSupervisorProcess:
    def test_cli_restarts_killed_service_then_stops_it(self, home, sleeper):
        result = _cli("start", "demo", "--restart", "on-failure", "-c", sleeper)
        assert result.returncode == 0, result.stdout + result.stderr
        assert "Supervisor started" in result.stdout
        first = load_state("demo")
        assert f"PID {first.pid}" in result.stdout
        assert not _gone(first.pid)

        psutil.Process(first.pid).kill()

        second = _state_when("demo", status="running", restart_count=1)
        assert second.pid != first.pid
        assert second.supervisor_pid == first.supervisor_pid

        result = _cli("stop", "demo")
        assert result.returncode == 0, result.stdout + result.stderr
        assert "stopped" in result.stdout
        _wait_for(lambda: _gone(second.pid), "the service to exit")
        assert _gone(second.supervisor_pid)
        assert load_state("demo").status == "stopped"

    def test_cli_reports_command_that_cannot_start(self, home):
        result = _cli("start", "bad", "--restart", "always", "-c", "/no/such/command-238")
        assert result.returncode == 1
        assert "Failed to start" in result.stdout
        assert "Supervisor started" not in result.stdout
        assert load_state("bad").status == "failed"
        assert _supervisors(home) == []

    def test_list_and_stop_in_restart_gap(self, home, sleeper, monkeypatch):
        monkeypatch.setenv("MCLI_SERVICE_RESTART_DELAY", LONG_DELAY)
        manager = ServiceManager()
        pid = manager.start_service(
            ServiceConfig(name="gap", command=sleeper, restart_policy="always")
        )
        psutil.Process(pid).kill()
        waiting = _state_when("gap", status="restarting")

        assert manager.list_services()[0]["status"] == "restarting"
        assert manager.cleanup_stale() == 0
        assert load_state("gap") == waiting, "a read-only command changed the state"

        result = _cli("start", "gap", "-c", sleeper)
        assert "waiting to restart" in result.stdout
        assert len(_supervisors(home)) == 1

        result = _cli("stop", "gap")
        assert "stopped" in result.stdout, result.stdout + result.stderr
        assert _gone(waiting.supervisor_pid)
        state = load_state("gap")
        assert (state.status, state.pid, state.supervisor_pid) == ("stopped", None, None)

    def test_restart_keeps_policy_with_one_supervisor_and_one_child(self, home, sleeper):
        manager = ServiceManager()
        manager.start_service(ServiceConfig(name="re", command=sleeper, restart_policy="always"))
        old = load_state("re")

        result = _cli("restart", "re")

        assert result.returncode == 0, result.stdout + result.stderr
        assert "Supervisor started" in result.stdout
        new = load_state("re")
        assert new.config["restart_policy"] == "always"
        assert _gone(old.supervisor_pid)
        _wait_for(lambda: _gone(old.pid), "the old service to exit")
        assert _supervisors(home) == [new.supervisor_pid]
        children = psutil.Process(new.supervisor_pid).children()
        assert [child.pid for child in children] == [new.pid]

    def test_concurrent_starts_leave_one_supervisor(self, home, sleeper):
        config = ServiceConfig(name="twice", command=sleeper, restart_policy="always")
        pids = []
        threads = [
            threading.Thread(target=lambda: pids.append(ServiceManager().start_service(config)))
            for _ in range(3)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        state = load_state("twice")
        assert [pid for pid in pids if pid] == [state.pid]
        _wait_for(lambda: _supervisors(home) == [state.supervisor_pid], "one supervisor")

    def test_env_reaches_service_but_not_command_line_or_state(self, home, tmp_path):
        out = tmp_path / "out.txt"
        command = _script(
            tmp_path,
            "import os, time\n"
            f"open({str(out)!r}, 'w').write(os.environ['TOKEN_238'] + '|' + os.getcwd())\n"
            "time.sleep(600)\n",
        )
        ServiceManager().start_service(
            ServiceConfig(
                name="env", command=command, restart_policy="always", env={"TOKEN_238": "s3cret"}
            )
        )
        _wait_for(lambda: out.exists() and out.read_text(), "the service output")

        token, cwd = out.read_text().split("|")
        assert token == "s3cret"
        assert Path(cwd).samefile(tmp_path)
        state = load_state("env")
        for pid in (state.pid, state.supervisor_pid):
            assert "s3cret" not in " ".join(psutil.Process(pid).cmdline())
        for path in home.rglob("*"):
            if path.is_file():
                assert "s3cret" not in path.read_text(errors="replace"), path

    def test_module_in_callers_directory_does_not_shadow_mcli(self, home, sleeper, tmp_path):
        (tmp_path / "psutil.py").write_text("raise SystemExit('shadowed')\n")
        pid = ServiceManager().start_service(
            ServiceConfig(name="shadow", command=sleeper, restart_policy="always")
        )
        assert pid, (home / "services/logs/shadow.supervisor.log").read_text()

    def test_stop_spares_process_that_reused_supervisor_pid(self, home):
        proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"])
        try:
            created = psutil.Process(proc.pid).create_time()
            save_state(
                ServiceState(
                    name="reused",
                    status="restarting",
                    supervisor_pid=proc.pid,
                    supervisor_create_time=created - 100,
                )
            )
            assert ServiceManager().stop_service("reused") is True
            assert proc.poll() is None, "an unrelated process was killed"
            assert load_state("reused").supervisor_pid is None
        finally:
            proc.kill()
            proc.wait()

    def test_dead_supervisor_in_gap_is_reported_stopped(self, home):
        save_state(ServiceState(name="reboot", status="restarting"))
        assert ServiceManager().get_service_status("reboot")["status"] == "stopped"
        assert load_state("reboot").status == "stopped"


class TestRestartPolicy:
    """Run the supervisor loop in this process until it ends by itself."""

    @pytest.fixture(autouse=True)
    def no_delay(self, home, monkeypatch):
        monkeypatch.setenv("MCLI_SERVICE_RESTART_DELAY", "0")

    @staticmethod
    def _run(command, policy):
        from mcli.lib.services.supervisor import supervise

        started = []
        supervise(
            ServiceConfig(name="loop", command=command, restart_policy=policy), started.append
        )
        assert len(started) == 1
        return started[0], load_state("loop")

    def test_on_failure_does_not_restart_clean_exit(self, tmp_path):
        pid, state = self._run(_script(tmp_path, ""), "on-failure")
        assert pid
        assert (state.status, state.restart_count, state.pid) == ("stopped", 0, None)
        assert state.supervisor_pid is None

    @pytest.mark.parametrize(
        ("policy", "body"),
        [
            ("on-failure", "raise SystemExit(3)"),
            ("on-failure", "import os; os.kill(os.getpid(), 9)"),
            ("always", ""),
        ],
    )
    def test_restarts_until_the_limit_then_fails(self, tmp_path, monkeypatch, policy, body):
        monkeypatch.setattr(ServiceDefaults, "MAX_RESTART_ATTEMPTS", 2)
        _, state = self._run(_script(tmp_path, body), policy)
        assert (state.status, state.restart_count) == ("failed", 2)
        assert state.supervisor_pid is None

    def test_old_restarts_leave_the_window(self, tmp_path, monkeypatch):
        monkeypatch.setattr(ServiceDefaults, "MAX_RESTART_ATTEMPTS", 1)
        monkeypatch.setattr(ServiceDefaults, "RESTART_WINDOW", 0)
        counter = tmp_path / "count"
        body = (
            f"p = {str(counter)!r}\nopen(p, 'a').write('x')\n"
            "raise SystemExit(len(open(p).read()) < 4)"
        )
        _, state = self._run(_script(tmp_path, body), "on-failure")
        assert (state.status, state.restart_count) == ("stopped", 3)

    def test_supervisor_gives_up_when_the_state_is_no_longer_its_own(self, tmp_path):
        state_file = state_module._state_path("loop")
        body = f"import os\nos.remove({str(state_file)!r})\nraise SystemExit(1)"
        # The service waits until its state is recorded, then removes it.
        wait = f"import os, time\nwhile not os.path.exists({str(state_file)!r}): time.sleep(0.01)\n"
        _, state = self._run(_script(tmp_path, wait + body), "always")
        assert state is None

    def test_never_starts_no_supervisor(self, home, sleeper):
        pid = ServiceManager().start_service(ServiceConfig(name="plain", command=sleeper))
        assert pid
        assert load_state("plain").supervisor_pid is None
        assert _supervisors(home) == []


@pytest.mark.parametrize(
    ("value", "expected"),
    [("0.5", 0.5), ("0", 0.0), ("-1", 2), ("abc", 2), (None, 2)],
)
def test_restart_delay_setting(monkeypatch, value, expected):
    from mcli.lib.services.supervisor import restart_delay

    if value is None:
        monkeypatch.delenv("MCLI_SERVICE_RESTART_DELAY", raising=False)
    else:
        monkeypatch.setenv("MCLI_SERVICE_RESTART_DELAY", value)
    assert restart_delay() == expected


def test_state_file_without_supervisor_fields_loads(home):
    state_module._state_path("old").write_text(
        json.dumps({"name": "old", "status": "stopped", "restart_count": 4, "create_time": 1.0})
    )
    state = load_state("old")
    assert (state.restart_count, state.supervisor_pid) == (4, None)


def test_windows_starts_supervisor_without_a_console(home, monkeypatch):
    """Windows ignores start_new_session; it needs creation flags."""
    from mcli.lib.services import manager as manager_module

    calls = {}

    def fake_popen(args, **kwargs):
        calls.update(kwargs, args=args)
        raise OSError("stop here")

    monkeypatch.setattr(manager_module.sys, "platform", "win32")
    monkeypatch.setattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200, raising=False)
    monkeypatch.setattr(subprocess, "CREATE_NO_WINDOW", 0x8000000, raising=False)
    monkeypatch.setattr(manager_module.subprocess, "Popen", fake_popen)

    pid = ServiceManager().start_service(
        ServiceConfig(name="win", command="x", restart_policy="always")
    )

    assert pid is None
    assert calls["args"][0] == sys.executable
    assert calls["creationflags"] == 0x8000200
    assert "start_new_session" not in calls
