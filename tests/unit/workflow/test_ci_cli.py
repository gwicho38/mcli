"""CliRunner tests for the `mcli ci` group."""

import os
import shutil
import subprocess
import sys
from unittest.mock import patch

import pytest
from click.testing import CliRunner

from mcli.workflow.ci.ci import ci

HOSTED_WF = """\
name: ci
on:
  push:
  pull_request:
jobs:
  test:
    runs-on: ubuntu-latest
    steps:
      - run: echo hi
"""


@pytest.fixture(autouse=True)
def isolated_git_environment(monkeypatch):
    for name in list(os.environ):
        if name.startswith("GIT_"):
            monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")


class TestMigrate:
    def test_migrate_strips_triggers_and_adds_fallback(self, tmp_path, monkeypatch):
        wfdir = tmp_path / ".github" / "workflows"
        wfdir.mkdir(parents=True)
        (wfdir / "ci.yml").write_text(HOSTED_WF)
        monkeypatch.chdir(tmp_path)
        with (
            patch("mcli.workflow.ci.ci.has_online_runner", return_value=False),
            patch("mcli.workflow.ci.ci.detect_test_command", return_value="make test"),
        ):
            res = CliRunner().invoke(ci, ["migrate"])
        assert res.exit_code == 0, res.output
        out = (wfdir / "ci.yml").read_text()
        assert "push:" not in out and "pull_request:" not in out
        assert (wfdir / "self-hosted-ci.yml").exists()
        # no runner -> fallback has no pull_request trigger
        assert "pull_request:" not in (wfdir / "self-hosted-ci.yml").read_text()

    def test_migrate_dry_run_makes_no_changes(self, tmp_path, monkeypatch):
        wfdir = tmp_path / ".github" / "workflows"
        wfdir.mkdir(parents=True)
        (wfdir / "ci.yml").write_text(HOSTED_WF)
        monkeypatch.chdir(tmp_path)
        with (
            patch("mcli.workflow.ci.ci.has_online_runner", return_value=False),
            patch("mcli.workflow.ci.ci.detect_test_command", return_value="make test"),
        ):
            res = CliRunner().invoke(ci, ["migrate", "--dry-run"])
        assert res.exit_code == 0
        assert (wfdir / "ci.yml").read_text() == HOSTED_WF  # unchanged
        assert not (wfdir / "self-hosted-ci.yml").exists()


from mcli.workflow.ci.act_runner import PreflightResult


class TestPreflightCommand:
    def _run(self, result, has_runner):
        with (
            patch("mcli.workflow.ci.ci.current_repo_slug", return_value="o/r"),
            patch("mcli.workflow.ci.ci.preflight_fn", return_value=result),
            patch("mcli.workflow.ci.ci.has_online_runner", return_value=has_runner),
        ):
            return CliRunner().invoke(ci, ["preflight"])

    def test_pass_exit_0(self):
        assert self._run(PreflightResult.PASS, False).exit_code == 0

    def test_fail_exit_1(self):
        assert self._run(PreflightResult.FAIL, False).exit_code == 1

    def test_unreachable_no_runner_exit_2(self):
        res = self._run(PreflightResult.UNREACHABLE, False)
        assert res.exit_code == 2
        assert "cannot validate" in res.output.lower()

    def test_unreachable_with_runner_exit_3(self):
        res = self._run(PreflightResult.UNREACHABLE, True)
        assert res.exit_code == 3  # signals: push and let runner validate
        assert "runner" in res.output.lower()

    def test_not_validated_exit_2_even_with_runner(self):
        """#242: act ran no job. Exit 2 (cannot validate), never 0, and an
        online runner does not turn it into exit 3."""
        res = self._run(PreflightResult.NOT_VALIDATED, True)
        assert res.exit_code == 2, res.output
        assert "nothing was validated" in res.output.lower()

    def test_lock_timeout_flag_is_forwarded(self):
        with (
            patch("mcli.workflow.ci.ci.current_repo_slug", return_value="o/r"),
            patch(
                "mcli.workflow.ci.ci.preflight_fn", return_value=PreflightResult.PASS
            ) as preflight_fn,
            patch("mcli.workflow.ci.ci.has_online_runner", return_value=False),
        ):
            res = CliRunner().invoke(ci, ["preflight", "--lock-timeout", "5"])
        assert res.exit_code == 0
        assert preflight_fn.call_args.kwargs["lock_timeout"] == 5.0

    def test_default_leaves_lock_timeout_unset(self):
        """No flag -> None, so act_lock applies the env var or the 600s default."""
        with (
            patch("mcli.workflow.ci.ci.current_repo_slug", return_value="o/r"),
            patch(
                "mcli.workflow.ci.ci.preflight_fn", return_value=PreflightResult.PASS
            ) as preflight_fn,
            patch("mcli.workflow.ci.ci.has_online_runner", return_value=False),
        ):
            CliRunner().invoke(ci, ["preflight"])
        assert preflight_fn.call_args.kwargs["lock_timeout"] is None


class TestDoctorAndHook:
    def test_doctor_reports_status(self):
        with (
            patch("mcli.workflow.ci.ci.act_available", return_value=True),
            patch("mcli.workflow.ci.ci.docker_running", return_value=False),
            patch("mcli.workflow.ci.ci.current_repo_slug", return_value="o/r"),
            patch("mcli.workflow.ci.ci.has_online_runner", return_value=False),
        ):
            res = CliRunner().invoke(ci, ["doctor"])
        assert res.exit_code == 0
        assert "act" in res.output.lower()
        assert "docker" in res.output.lower()

    def test_install_hook_writes_pre_push(self, tmp_path, monkeypatch, isolated_git_environment):
        subprocess.run(["git", "init", str(tmp_path)], check=True, capture_output=True)
        hooks = tmp_path / ".git" / "hooks"
        monkeypatch.chdir(tmp_path)
        res = CliRunner().invoke(ci, ["install-hook"])
        assert res.exit_code == 0
        hook = hooks / "pre-push"
        assert hook.exists()
        assert "mcli ci preflight" in hook.read_text()
        assert (
            sys.platform == "win32" or hook.stat().st_mode & 0o111
        )  # executable (no exec bit on Windows)

    def test_pre_push_hook_blocks_only_on_real_failure(self, tmp_path, monkeypatch):
        """Hook blocks on preflight exit 1, allows exit 0/2/3 (cannot-validate)."""
        import subprocess as sp

        from mcli.workflow.ci.ci import PRE_PUSH_HOOK

        hook = tmp_path / "pre-push"
        hook.write_text(PRE_PUSH_HOOK)
        for code, should_block in [(0, False), (1, True), (2, False), (3, False)]:
            # stub `mcli` on PATH that just exits with `code`
            stub_dir = tmp_path / f"bin{code}"
            stub_dir.mkdir()
            (stub_dir / "mcli").write_text(f"#!/usr/bin/env bash\nexit {code}\n")
            (stub_dir / "mcli").chmod(0o755)
            env = {"PATH": f"{stub_dir}:/usr/bin:/bin"}
            res = sp.run(["bash", str(hook)], env=env, capture_output=True, text=True)
            blocked = res.returncode != 0
            assert blocked is should_block, f"code={code} expected block={should_block}"

    def test_pre_push_hook_warns_when_nothing_was_validated(self, tmp_path):
        """#242: exit 2/3 still allow the push (an environment problem or a repo
        with no gate must not wedge pushes), but never silently: the hook says
        that nothing was validated."""
        import subprocess as sp

        from mcli.workflow.ci.ci import PRE_PUSH_HOOK

        hook = tmp_path / "pre-push"
        hook.write_text(PRE_PUSH_HOOK)
        for code in (2, 3):
            stub_dir = tmp_path / f"warn{code}"
            stub_dir.mkdir()
            (stub_dir / "mcli").write_text(f"#!/usr/bin/env bash\nexit {code}\n")
            (stub_dir / "mcli").chmod(0o755)
            env = {"PATH": f"{stub_dir}:/usr/bin:/bin"}
            res = sp.run(["bash", str(hook)], env=env, capture_output=True, text=True)
            assert res.returncode == 0, f"code={code} should not block"
            assert "not validated" in res.stderr.lower(), f"code={code}: {res.stderr!r}"

    def test_pre_push_hook_blocks_when_mcli_is_not_on_path(self, tmp_path):
        """A gate that cannot run must not pass.

        Git hooks inherit the environment of whatever invoked `git`, which is
        not necessarily a login shell — an IDE, a GUI client or a cron job can
        all push with a PATH that does not contain `mcli`. bash then exits 127
        and, if the hook only treats exit 1 as failure, the push sails through
        with nothing validated. That is indistinguishable from having no hook
        installed at all, which is the whole point of installing one.
        """
        import subprocess as sp

        from mcli.workflow.ci.ci import PRE_PUSH_HOOK

        hook = tmp_path / "pre-push"
        hook.write_text(PRE_PUSH_HOOK)
        # A real PATH (bash itself must be findable) that has no `mcli` on it.
        env = {"PATH": "/usr/bin:/bin"}
        assert (
            shutil.which("mcli", path=env["PATH"]) is None
        ), "test precondition: mcli must not be on the stripped PATH"
        res = sp.run(["bash", str(hook)], env=env, capture_output=True, text=True)
        assert res.returncode != 0, (
            "hook allowed the push while mcli was unreachable — the gate never "
            f"ran. stdout={res.stdout!r} stderr={res.stderr!r}"
        )
        assert "mcli" in (res.stderr + res.stdout).lower()


from mcli.workflow.ci import ci as ci_mod


class TestPrCommand:
    def _invoke(self, result, has_runner):
        with (
            patch("mcli.workflow.ci.ci.current_repo_slug", return_value="o/r"),
            patch("mcli.workflow.ci.ci.preflight_fn", return_value=result),
            patch("mcli.workflow.ci.ci.has_online_runner", return_value=has_runner),
            patch("mcli.workflow.ci.ci.subprocess.run") as run,
        ):
            res = CliRunner().invoke(ci, ["pr"])
        return res, run

    def test_pr_pass_creates_pr(self):
        res, run = self._invoke(PreflightResult.PASS, False)
        assert res.exit_code == 0, res.output
        assert run.call_count == 1  # gh pr create

    def test_pr_fail_exit_1_no_shell(self):
        res, run = self._invoke(PreflightResult.FAIL, False)
        assert res.exit_code == 1
        run.assert_not_called()

    def test_pr_unreachable_no_runner_exit_2(self):
        res, run = self._invoke(PreflightResult.UNREACHABLE, False)
        assert res.exit_code == 2
        run.assert_not_called()

    def test_pr_not_validated_exit_2_no_shell(self):
        res, run = self._invoke(PreflightResult.NOT_VALIDATED, True)
        assert res.exit_code == 2, res.output
        run.assert_not_called()

    def test_pr_unreachable_with_runner_pushes_then_prs(self):
        res, run = self._invoke(PreflightResult.UNREACHABLE, True)
        assert res.exit_code == 0, res.output
        assert run.call_count == 2  # git push + gh pr create


class TestRepoSlug:
    def _slug(self, url):
        cp = type("CP", (), {"stdout": url, "returncode": 0})()
        with patch("mcli.workflow.ci.ci.subprocess.run", return_value=cp):
            return ci_mod.current_repo_slug()

    def test_https_github(self):
        assert self._slug("https://github.com/owner/repo.git\n") == "owner/repo"

    def test_ssh_github(self):
        assert self._slug("git@github.com:owner/repo.git") == "owner/repo"

    def test_https_no_dotgit_trailing_slash(self):
        assert self._slug("https://github.com/owner/repo/") == "owner/repo"

    def test_non_github_returns_none(self):
        assert self._slug("git@bitbucket.org:owner/repo.git") is None

    def test_ghe_returns_none(self):
        assert self._slug("https://github.example.com/owner/repo.git") is None


def git_repo(path):
    subprocess.run(["git", "init", str(path)], check=True, capture_output=True)
    subprocess.run(
        [
            "git",
            "-C",
            str(path),
            "-c",
            "commit.gpgsign=false",
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.invalid",
            "commit",
            "--allow-empty",
            "-m",
            "Initial test repository",
        ],
        check=True,
        capture_output=True,
    )


def test_install_hook_from_linked_worktree(tmp_path, monkeypatch, isolated_git_environment):
    repo, worktree = tmp_path / "repo", tmp_path / "linked"
    git_repo(repo)
    subprocess.run(
        ["git", "-C", str(repo), "worktree", "add", "-b", "linked", str(worktree)],
        check=True,
        capture_output=True,
    )
    monkeypatch.chdir(worktree)
    result = CliRunner().invoke(ci, ["install-hook"])
    assert result.exit_code == 0, result.output
    hook = repo / ".git" / "hooks" / "pre-push"
    assert "mcli ci preflight" in hook.read_text()
    assert sys.platform == "win32" or hook.stat().st_mode & 0o111  # no exec bit on Windows
    assert (worktree / ".git").is_file()


@pytest.mark.parametrize("absolute", [False, True])
def test_install_hook_respects_configured_path_from_subdirectory(tmp_path, monkeypatch, absolute):
    repo = tmp_path / "repo"
    git_repo(repo)
    hooks = tmp_path / "custom hooks" if absolute else repo / "custom hooks"
    value = str(hooks) if absolute else "custom hooks"
    subprocess.run(["git", "-C", str(repo), "config", "core.hooksPath", value], check=True)
    nested = repo / "nested"
    nested.mkdir()
    monkeypatch.chdir(nested)
    result = CliRunner().invoke(ci, ["install-hook"])
    assert result.exit_code == 0, result.output
    hook = hooks / "pre-push"
    assert "mcli ci preflight" in hook.read_text()
    assert sys.platform == "win32" or hook.stat().st_mode & 0o111  # no exec bit on Windows
    assert not (repo / ".git" / "hooks" / "pre-push").exists()


def test_install_hook_rejects_a_non_repository(tmp_path, monkeypatch, isolated_git_environment):
    monkeypatch.chdir(tmp_path)
    result = CliRunner().invoke(ci, ["install-hook"])
    assert result.exit_code != 0
    assert not (tmp_path / ".git").exists()
