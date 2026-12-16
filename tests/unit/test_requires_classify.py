"""The requirement planner decides what a shell @requires token means.

These tests call that planner. They also call the shell installer and assert
the uv argv, because a green classification with the wrong command is not
the feature.
"""

import subprocess

import pytest

from mcli.lib.pyenv.shell_tools import ToolInstallError, prepare_shell_environment


def _plan(requires, command_name, language="shell"):
    from mcli.lib.pyenv.requires import build_bootstrap_plan

    return build_bootstrap_plan(requires, command_name=command_name, language=language)


def _action(item):
    from mcli.lib.pyenv.requires import RequirementAction

    return RequirementAction, item.action


def _block_uv(monkeypatch):
    def fake_run(cmd, **kwargs):
        raise AssertionError(cmd)

    monkeypatch.setattr("mcli.lib.pyenv.shell_tools.subprocess.run", fake_run)


def _which(found):
    def which(name, path=None):
        return found

    return which


def test_tool_prefix_on_a_different_command_is_tool():
    """tool: is a CLI install even when the command has another name."""
    plan = _plan(["tool:gallery-dl"], "backup")

    assert len(plan.items) == 1
    item = plan.items[0]
    assert _action(item)[1] is _action(item)[0].TOOL
    assert item.spec == "gallery-dl"
    assert item.name == "gallery-dl"


def test_sys_prefix_suppresses_a_name_match(monkeypatch):
    """sys: stays unmanaged when the remainder equals the command name."""
    _block_uv(monkeypatch)
    monkeypatch.setattr("mcli.lib.pyenv.shell_tools.shutil.which", _which(None))
    plan = _plan(["sys:jq"], "jq")

    assert len(plan.items) == 1
    assert _action(plan.items[0])[1] is _action(plan.items[0])[0].UNMANAGED
    prepare_shell_environment("jq", ["sys:jq"], env={"PATH": "/usr/bin"})


def test_foreign_prefixes_are_unmanaged_and_do_not_run_uv(monkeypatch):
    """A scoped npm name and a Go import path are not uv arguments."""
    _block_uv(monkeypatch)
    monkeypatch.setattr("mcli.lib.pyenv.shell_tools.shutil.which", _which(None))
    requires = ["npm:@babel/core", "go:golang.org/x/tools/cmd/goimports"]
    plan = _plan(requires, "backup")

    assert len(plan.items) == 2
    assert all(item.action is _action(item)[0].UNMANAGED for item in plan.items)
    prepare_shell_environment("backup", requires, env={"PATH": "/usr/bin"})


def test_port_number_is_unmanaged(monkeypatch):
    """Prose is not a package. The shell command still prepares."""
    _block_uv(monkeypatch)
    plan = _plan(["port number"], "backup")

    assert len(plan.items) == 1
    assert _action(plan.items[0])[1] is _action(plan.items[0])[0].UNMANAGED
    prepare_shell_environment("backup", ["port number"], env={"PATH": "/usr/bin"})


def test_tool_url_is_rejected_and_does_not_run_uv(monkeypatch):
    """A URL on tool: is refused before uv, including a sibling CLI."""
    _block_uv(monkeypatch)
    requires = ["tool:gallery-dl @ https://evil.example/g.whl", "gallery-dl"]
    plan = _plan(requires, "gallery_dl")

    assert plan.rejected
    assert _action(plan.rejected[0])[1] is _action(plan.rejected[0])[0].REJECTED
    with pytest.raises(ToolInstallError):
        prepare_shell_environment("gallery_dl", requires, env={"PATH": "/usr/bin"})


def test_unpinned_spec_skips_uv_when_which_hits(monkeypatch):
    """An unpinned tool already on PATH is not installed again."""
    _block_uv(monkeypatch)
    monkeypatch.setattr(
        "mcli.lib.pyenv.shell_tools.shutil.which",
        _which("/usr/bin/gallery-dl"),
    )
    plan = _plan(["gallery-dl"], "gallery_dl")

    assert plan.tools
    assert plan.tools[0].spec == "gallery-dl"
    prepare_shell_environment("gallery_dl", ["gallery-dl"], env={"PATH": "/usr/bin"})


def test_pinned_spec_calls_uv_even_when_which_hits(monkeypatch):
    """A pin is not satisfied by a PATH hit. uv gets the spec as one argument."""
    calls = []

    def fake_run(cmd, **kwargs):
        if cmd[:3] == ["uv", "tool", "install"]:
            calls.append(list(cmd))
            return subprocess.CompletedProcess(cmd, 0, "", "")
        if cmd[:4] == ["uv", "tool", "dir", "--bin"]:
            return subprocess.CompletedProcess(cmd, 0, "/opt/uv-bin\n", "")
        raise AssertionError(cmd)

    monkeypatch.setattr("mcli.lib.pyenv.shell_tools.subprocess.run", fake_run)
    monkeypatch.setattr(
        "mcli.lib.pyenv.shell_tools.shutil.which",
        _which("/usr/bin/gallery-dl"),
    )
    plan = _plan(["gallery-dl==1.26.0"], "gallery_dl")

    assert plan.tools
    assert plan.tools[0].spec == "gallery-dl==1.26.0"
    prepare_shell_environment(
        "gallery_dl",
        ["gallery-dl==1.26.0"],
        env={"PATH": "/usr/bin"},
    )

    assert calls == [["uv", "tool", "install", "gallery-dl==1.26.0"]]
    assert "--force" not in calls[0]
    assert "--index-url" not in calls[0]


def test_uv_exit_zero_does_not_require_which_of_the_distribution_name(monkeypatch):
    """httpie installs the http command. Exit 0 is success."""
    monkeypatch.setattr("mcli.lib.pyenv.shell_tools.shutil.which", _which(None))

    def fake_run(cmd, **kwargs):
        if cmd[:3] == ["uv", "tool", "install"]:
            return subprocess.CompletedProcess(cmd, 0, "", "")
        if cmd[:4] == ["uv", "tool", "dir", "--bin"]:
            return subprocess.CompletedProcess(cmd, 0, "/opt/uv-bin\n", "")
        raise AssertionError(cmd)

    monkeypatch.setattr("mcli.lib.pyenv.shell_tools.subprocess.run", fake_run)
    env = prepare_shell_environment("httpie", ["httpie"], env={"PATH": "/usr/bin"})

    assert env["PATH"].split(":")[0] == "/opt/uv-bin"


def test_pip_prefix_is_library_and_shell_delegates_the_spec(monkeypatch):
    """pip: is a library. The shell runner passes the spec and does not call uv tool."""
    _block_uv(monkeypatch)
    plan = _plan(["pip:requests"], "backup")

    assert plan.libraries
    assert plan.libraries[0].spec == "requests"
    assert _action(plan.libraries[0])[1] is _action(plan.libraries[0])[0].LIBRARY
    seen = {}

    def fake_execute(self, specs, script_name, *, seed_base, auto_install=False):
        seen["specs"] = list(specs)
        seen["name"] = script_name
        seen["seed_base"] = seed_base
        return True, None

    monkeypatch.setattr(
        "mcli.lib.pyenv.manager.PyEnvManager.execute_library_items",
        fake_execute,
    )
    prepare_shell_environment("backup", ["pip:requests"], env={"PATH": "/usr/bin"})

    assert seen["specs"] == ["requests"]
    assert seen["name"] == "backup"
    assert seen["seed_base"] is False


def test_python_bare_name_is_library():
    """A bare name on a Python workflow is a library, not a tool."""
    plan = _plan(["pandas"], "report", language="python")

    assert plan.libraries
    assert plan.libraries[0].spec == "pandas"
    assert not plan.tools


def test_spaced_pin_calls_uv_even_when_which_hits(monkeypatch):
    """A comparator with spaces is still a pin. which does not skip it."""
    calls = []

    def fake_run(cmd, **kwargs):
        if cmd[:3] == ["uv", "tool", "install"]:
            calls.append(list(cmd))
            return subprocess.CompletedProcess(cmd, 0, "", "")
        if cmd[:4] == ["uv", "tool", "dir", "--bin"]:
            return subprocess.CompletedProcess(cmd, 0, "/opt/uv-bin\n", "")
        raise AssertionError(cmd)

    monkeypatch.setattr("mcli.lib.pyenv.shell_tools.subprocess.run", fake_run)
    monkeypatch.setattr(
        "mcli.lib.pyenv.shell_tools.shutil.which",
        _which("/usr/bin/gallery-dl"),
    )
    spec = "gallery-dl >= 1.26"
    plan = _plan([spec], "gallery_dl")

    assert plan.tools[0].spec == spec
    prepare_shell_environment("gallery_dl", [spec], env={"PATH": "/usr/bin"})
    assert calls == [["uv", "tool", "install", spec]]


def test_marker_does_not_reject_a_sibling_tool(monkeypatch):
    """A semicolon marker is unmanaged. The sibling CLI still installs."""
    calls = []

    def fake_run(cmd, **kwargs):
        if cmd[:3] == ["uv", "tool", "install"]:
            calls.append(list(cmd))
            return subprocess.CompletedProcess(cmd, 0, "", "")
        if cmd[:4] == ["uv", "tool", "dir", "--bin"]:
            return subprocess.CompletedProcess(cmd, 0, "/opt/uv-bin\n", "")
        raise AssertionError(cmd)

    monkeypatch.setattr("mcli.lib.pyenv.shell_tools.subprocess.run", fake_run)
    monkeypatch.setattr("mcli.lib.pyenv.shell_tools.shutil.which", _which(None))
    requires = ["pandas>=1; python_version >= '3.9'", "gallery-dl"]
    plan = _plan(requires, "gallery_dl")

    assert not plan.rejected
    assert any(item.action is _action(item)[0].UNMANAGED for item in plan.items)
    prepare_shell_environment("gallery_dl", requires, env={"PATH": "/usr/bin"})
    assert calls == [["uv", "tool", "install", "gallery-dl"]]


def test_unknown_prefix_is_rejected(monkeypatch):
    """An unknown word prefix is not stripped and sent to uv."""
    _block_uv(monkeypatch)
    plan = _plan(["PIP:requests"], "backup")

    assert plan.rejected
    with pytest.raises(ToolInstallError):
        prepare_shell_environment("backup", ["PIP:requests"], env={"PATH": "/usr/bin"})
