"""Windows shell interpreter lookup for shell workflows (binary-planting guard)."""

import sys

import pytest

from mcli.lib import script_loader
from mcli.lib.script_loader import _shell_script_argv


@pytest.fixture
def windows(monkeypatch):
    monkeypatch.setattr(script_loader.sys, "platform", "win32")


def test_posix_runs_script_directly(monkeypatch, tmp_path):
    monkeypatch.setattr(script_loader.sys, "platform", "linux")
    assert _shell_script_argv(tmp_path / "s.sh", {"shell": "evil"}) == [str(tmp_path / "s.sh")]


def test_disallowed_shell_rejected(windows, tmp_path):
    with pytest.raises(ValueError, match="not allowed"):
        _shell_script_argv(tmp_path / "s.sh", {"shell": "powershell"})


@pytest.mark.parametrize("name", ["C:/tools/bash", "..\\bash", "bin/bash"])
def test_path_separator_rejected(windows, tmp_path, name):
    with pytest.raises(ValueError, match="not allowed"):
        _shell_script_argv(tmp_path / "s.sh", {"shell": name})


@pytest.mark.skipif(sys.platform != "win32", reason="Windows executable lookup")
def test_bash_planted_in_cwd_is_not_picked(tmp_path, monkeypatch):
    planted = tmp_path / "bash.exe"
    planted.write_bytes(b"MZ")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PATH", "." + ";" + str(tmp_path) + ";" + "")
    with pytest.raises(FileNotFoundError, match="not searched"):
        _shell_script_argv(tmp_path / "s.sh", {})


@pytest.mark.skipif(sys.platform != "win32", reason="Windows executable lookup")
def test_bash_on_path_outside_cwd_is_used(tmp_path, monkeypatch):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    (bindir / "bash.exe").write_bytes(b"MZ")
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.chdir(work)
    monkeypatch.setenv("PATH", str(bindir))
    argv = _shell_script_argv(work / "s.sh", {})
    assert argv[0].lower() == str(bindir / "bash.exe").lower()
