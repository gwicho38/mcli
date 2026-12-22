"""IPFS daemon lifecycle: tracked start, verified startup, stop, signals (#177).

These tests run a fake ``ipfs`` program as a real process. No test may start or
stop a real IPFS daemon.
"""

import os
import signal
import subprocess
import sys
import time
from unittest.mock import patch

import psutil
import pytest
from click.testing import CliRunner

from mcli.app.sync_cmd import sync_group
from mcli.lib.constants import IpfsDefaults
from mcli.lib.ipfs_utils import DaemonStart, start_daemon
from mcli.lib.paths import get_data_dir

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="fake ipfs is a POSIX script")

FAKE_IPFS = """#!{python}
import os, signal, sys, time
if sys.argv[1:] != ["daemon"]:
    sys.exit(0)
if os.environ.get("FAKE_IPFS_EXIT"):
    sys.exit(int(os.environ["FAKE_IPFS_EXIT"]))
def stop(signum, frame):
    open(os.environ["FAKE_IPFS_DIR"] + "/graceful", "w").close()
    sys.exit(0)
signal.signal(signal.SIGTERM, stop)
with open(os.environ["FAKE_IPFS_DIR"] + "/pid.tmp", "w") as f:
    f.write(str(os.getpid()))
os.rename(os.environ["FAKE_IPFS_DIR"] + "/pid.tmp", os.environ["FAKE_IPFS_DIR"] + "/pid")
time.sleep(60)
"""


def _wait_for(predicate, timeout=15.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return False


def _alive(pid):
    try:
        return psutil.Process(pid).status() != psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return False


@pytest.fixture
def pid_file():
    path = get_data_dir() / "ipfs-daemon.pid"
    path.unlink(missing_ok=True)
    yield path
    path.unlink(missing_ok=True)


@pytest.fixture
def fake_ipfs(tmp_path, monkeypatch, pid_file):
    """Put a fake ``ipfs`` first on PATH, with an initialized repo in a temp HOME."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    script = bin_dir / "ipfs"
    script.write_text(FAKE_IPFS.format(python=sys.executable))
    script.chmod(0o755)
    home = tmp_path / "home"
    (home / ".ipfs").mkdir(parents=True)
    (home / ".ipfs" / "config").write_text("{}")
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("HOME", str(home))
    # A `pip install --user` mcli is found through HOME, so child pythons need the path.
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join(filter(None, sys.path)))
    monkeypatch.setenv("FAKE_IPFS_DIR", str(tmp_path))
    yield tmp_path
    started = tmp_path / "pid"
    if started.exists() and _alive(int(started.read_text())):
        os.kill(int(started.read_text()), signal.SIGKILL)


def _api_up_when_started(fake_dir):
    """The API answers as soon as the fake daemon process is up."""
    return lambda: (fake_dir / "pid").exists()


def test_auto_started_daemon_is_tracked_and_sync_stop_stops_it(fake_ipfs, pid_file):
    from mcli.lib.ipfs_utils import ensure_daemon_running

    with patch("mcli.lib.ipfs_utils.ipfs_daemon_running", _api_up_when_started(fake_ipfs)):
        assert ensure_daemon_running() is True
    daemon_pid = int((fake_ipfs / "pid").read_text())
    assert pid_file.exists(), "an auto-started daemon must be tracked"
    assert int(pid_file.read_text()) == daemon_pid

    result = CliRunner().invoke(sync_group, ["stop"])

    assert result.exit_code == 0, result.output
    assert (fake_ipfs / "graceful").exists(), "daemon must get SIGTERM, not SIGKILL"
    assert not _alive(daemon_pid)
    assert not pid_file.exists()


def test_sync_init_reports_a_daemon_that_exits_at_once(fake_ipfs, pid_file, monkeypatch):
    monkeypatch.setenv("FAKE_IPFS_EXIT", "1")
    with (
        patch("mcli.app.sync_cmd._ipfs_daemon_running", return_value=False),
        patch("mcli.lib.ipfs_utils.ipfs_daemon_running", return_value=False),
    ):
        result = CliRunner().invoke(sync_group, ["init"])

    assert result.exit_code == 1, result.output
    assert "may still be initializing" not in result.output
    assert not pid_file.exists(), "a dead daemon must not stay tracked"


def test_self_ipfs_setup_tracks_the_daemon(fake_ipfs, pid_file):
    from mcli.self.ipfs_cmd import ipfs

    up = _api_up_when_started(fake_ipfs)
    with (
        patch("mcli.self.ipfs_cmd.ipfs_daemon_running", up),
        patch("mcli.lib.ipfs_utils.ipfs_daemon_running", up),
    ):
        result = CliRunner().invoke(ipfs, ["setup"])

    assert result.exit_code == 0, result.output
    assert pid_file.exists()
    assert int(pid_file.read_text()) == int((fake_ipfs / "pid").read_text())


def test_sync_stop_never_signals_a_reused_pid(pid_file):
    stranger = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        pid_file.write_text(str(stranger.pid))
        with patch("mcli.lib.ipfs_utils.ipfs_daemon_running", return_value=False):
            result = CliRunner().invoke(sync_group, ["stop"])
        assert result.exit_code == 0, result.output
        assert stranger.poll() is None, "an unrelated process was signalled"
        assert not pid_file.exists()
    finally:
        stranger.kill()
        stranger.wait()


def test_sync_stop_leaves_a_daemon_mcli_did_not_start(pid_file):
    with patch("mcli.lib.ipfs_utils.ipfs_daemon_running", return_value=True):
        result = CliRunner().invoke(sync_group, ["stop"])
    assert result.exit_code == 1, result.output
    assert "ipfs shutdown" in result.output


def test_foreground_forwards_sigterm_to_the_daemon(fake_ipfs):
    code = (
        "import mcli.app.sync_cmd as s; s._ipfs_daemon_running = lambda: False; "
        "s.sync_group(['init', '--foreground'])"
    )
    cli = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.DEVNULL)
    try:
        assert _wait_for((fake_ipfs / "pid").exists), "fake daemon did not start"
        daemon_pid = int((fake_ipfs / "pid").read_text())
        cli.terminate()
        cli.wait(timeout=15)
        assert _wait_for(lambda: not _alive(daemon_pid), timeout=5), "daemon was orphaned"
        assert (fake_ipfs / "graceful").exists()
    finally:
        if cli.poll() is None:
            cli.kill()
            cli.wait()


def test_second_start_waits_for_a_daemon_that_is_still_starting(fake_ipfs, pid_file, monkeypatch):
    """A second daemon would lose the repo lock and be reported as a failed start."""
    monkeypatch.setattr(IpfsDefaults, "DAEMON_STARTUP_TIMEOUT", 1)
    with patch("mcli.lib.ipfs_utils.ipfs_daemon_running", return_value=False):
        first_state, first_pid = start_daemon()
        assert _wait_for((fake_ipfs / "pid").exists), "fake daemon did not start"
        second_state, second_pid = start_daemon()
    if second_pid != first_pid:
        os.kill(first_pid, signal.SIGKILL)

    assert first_state is DaemonStart.STARTING
    assert (second_state, second_pid) == (DaemonStart.STARTING, first_pid)
    assert int(pid_file.read_text()) == first_pid


def test_daemon_is_tracked_before_the_startup_wait_ends(fake_ipfs, pid_file):
    """SIGTERM or SIGKILL to mcli during the wait skips every cleanup handler."""
    tracked_during_wait = []

    def api_up():
        tracked_during_wait.append(pid_file.exists())
        return True

    with patch("mcli.lib.ipfs_utils.ipfs_daemon_running", api_up):
        _, pid = start_daemon()
    if not _wait_for((fake_ipfs / "pid").exists):
        os.kill(pid, signal.SIGKILL)
    assert tracked_during_wait == [True]


def test_sync_stop_stops_a_daemon_behind_a_wrapper_script(fake_ipfs, pid_file):
    script = fake_ipfs / "bin" / "ipfs"
    real = fake_ipfs / "bin" / "real-daemon"
    script.rename(real)
    script.write_text(f'#!/bin/sh\n"{real}" "$@"\nexit $?\n')
    script.chmod(0o755)
    with patch("mcli.lib.ipfs_utils.ipfs_daemon_running", _api_up_when_started(fake_ipfs)):
        assert start_daemon()[0] is DaemonStart.READY

    result = CliRunner().invoke(sync_group, ["stop"])

    assert result.exit_code == 0, result.output
    assert not _alive(int((fake_ipfs / "pid").read_text())), "stopped only the wrapper"


def test_sync_stop_reports_a_daemon_it_may_not_signal(fake_ipfs, pid_file):
    with patch("mcli.lib.ipfs_utils.ipfs_daemon_running", _api_up_when_started(fake_ipfs)):
        start_daemon()
    with patch("psutil.Process.terminate", side_effect=psutil.AccessDenied()):
        result = CliRunner().invoke(sync_group, ["stop"])

    assert result.exit_code == 1
    assert "ipfs shutdown" in result.output
    assert pid_file.exists(), "the daemon still runs, so it must stay tracked"


def test_foreground_sigterm_right_after_the_daemon_starts(fake_ipfs):
    """SIGTERM can arrive before Popen returns to mcli."""
    code = """
import os, signal, subprocess, time
import mcli.lib.ipfs_utils as u
real = subprocess.Popen
def popen(*args, **kwargs):
    process = real(*args, **kwargs)
    while not os.path.exists(os.environ["FAKE_IPFS_DIR"] + "/pid"):
        time.sleep(0.05)
    os.kill(os.getpid(), signal.SIGTERM)
    return process
subprocess.Popen = popen
u.run_daemon_foreground()
"""
    subprocess.run([sys.executable, "-c", code], timeout=45, stdout=subprocess.DEVNULL)

    daemon_pid = int((fake_ipfs / "pid").read_text())
    assert _wait_for(lambda: not _alive(daemon_pid), timeout=5), "daemon was orphaned"
    assert (fake_ipfs / "graceful").exists()
