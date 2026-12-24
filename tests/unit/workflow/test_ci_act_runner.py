"""Unit tests for ci.act_runner."""

import json
import os
import shutil
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from mcli.workflow.ci.act_runner import (
    PreflightResult,
    build_act_command,
    default_container_arch,
    dispatch_workflows,
    list_jobs,
    native_gate_available,
    preflight,
    probe,
    run_act,
    run_native,
)


def _cp(returncode=0, stdout=""):
    return subprocess.CompletedProcess(
        args=["act"], returncode=returncode, stdout=stdout, stderr=""
    )


# What act prints when it really runs a job (runner/job_executor.go).
_JOB_OK = "[Conduit Elixir CI/test] 🏁  Job succeeded\n"
_JOB_FAILED = "[Conduit Elixir CI/test] 🏁  Job failed\n"
# The ONLY output of the #247 false green: act started, every job was skipped
# (an `if:` guard, or an unsupported `runs-on`), and act exited 0.
_DOCKER_HOST_ONLY = (
    "level=info msg=\"Using docker host 'unix:///Volumes/mac_extended/tmp/podman/"
    "podman-machine-default-api.sock', and daemon socket '-'\"\n"
)


class TestProbe:
    def test_probe_false_when_act_missing(self):
        with patch("shutil.which", return_value=None):
            assert probe() is False

    def test_probe_false_when_docker_down(self):
        with (
            patch("shutil.which", return_value="/usr/bin/act"),
            patch("mcli.workflow.ci.act_runner.docker_running", return_value=False),
        ):
            assert probe() is False

    def test_probe_true_when_all_ok(self):
        with (
            patch("shutil.which", return_value="/usr/bin/act"),
            patch("mcli.workflow.ci.act_runner.docker_running", return_value=True),
            patch("subprocess.run", return_value=_cp(0)),
        ):
            assert probe() is True

    def test_probe_does_not_load_repository_env(self):
        with (
            patch("shutil.which", return_value="/usr/bin/act"),
            patch("mcli.workflow.ci.act_runner.docker_running", return_value=True),
            patch("subprocess.run", return_value=_cp(0)) as run_m,
        ):
            assert probe() is True

        assert run_m.call_args.args[0] == ["act", "-l", "--env-file", os.devnull]


class TestBuildCommand:
    def test_uses_empty_explicit_env_file(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)

        assert build_act_command("pull_request")[:4] == [
            "act",
            "pull_request",
            "--env-file",
            os.devnull,
        ]

    def test_adds_secret_file_when_present(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        (tmp_path / ".secrets").write_text("X=1\n")
        cmd = build_act_command("pull_request")
        assert cmd[:2] == ["act", "pull_request"]
        assert "--secret-file" in cmd

    def test_no_secret_file(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        cmd = build_act_command("push")
        assert "--secret-file" not in cmd

    def test_workflow_job_arch_flags(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        cmd = build_act_command(
            "workflow_dispatch",
            workflow=".github/workflows/ci.yml",
            job="primary",
            arch="linux/arm64",
        )
        assert cmd[:2] == ["act", "workflow_dispatch"]
        assert cmd[cmd.index("-W") + 1] == ".github/workflows/ci.yml"
        assert cmd[cmd.index("-j") + 1] == "primary"
        assert cmd[cmd.index("--container-architecture") + 1] == "linux/arm64"
        env_values = [cmd[index + 1] for index, value in enumerate(cmd) if value == "--env"]
        assert env_values == ["RUNNER_ARCH=ARM64"]
        assert cmd[cmd.index("-P") + 1] == "ubuntu-latest=catthehacker/ubuntu:act-20.04"


class TestDefaultArch:
    def test_amd64_on_macos_arm(self):
        with (
            patch("mcli.workflow.ci.act_runner.sys.platform", "darwin"),
            patch("platform.machine", return_value="arm64"),
        ):
            assert default_container_arch() == "linux/arm64"

    def test_none_on_linux(self):
        with (
            patch("mcli.workflow.ci.act_runner.sys.platform", "linux"),
            patch("platform.machine", return_value="x86_64"),
        ):
            assert default_container_arch() is None


class TestDispatchWorkflows:
    def test_selects_ci_and_security_gates_without_deploys(self, tmp_path, monkeypatch):
        workflow_dir = tmp_path / ".github" / "workflows"
        workflow_dir.mkdir(parents=True)
        for name in (
            "elixir-ci.yml",
            "secret-scan.yml",
            "fly-deploy.yml",
            "dashboard-audit.yml",
            "self-hosted-ci.yml",
        ):
            (workflow_dir / name).write_text("name: test\n")
        monkeypatch.chdir(tmp_path)

        assert dispatch_workflows() == [
            ".github/workflows/elixir-ci.yml",
            ".github/workflows/secret-scan.yml",
        ]

    def test_selects_test_lint_and_check_gates(self, tmp_path, monkeypatch):
        """#242: a dispatch-only `test.yml` is a gate too. Selection is by name
        token, and deploy/release/publish/build workflows are never selected."""
        workflow_dir = tmp_path / ".github" / "workflows"
        workflow_dir.mkdir(parents=True)
        for name in (
            "test.yml",
            "lint.yml",
            "typecheck.yml",
            "quality-and-test.yml",
            "e2e-tests.yaml",
            "fastlane-ci.yml",
            "deploy.yml",
            "release.yml",
            "publish.yml",
            "ios-build.yml",
            "play-release-ops.yml",
            "test-deploy.yml",
            "self-hosted-ci.yml",
        ):
            (workflow_dir / name).write_text("name: test\n")
        monkeypatch.chdir(tmp_path)

        assert dispatch_workflows() == [
            ".github/workflows/e2e-tests.yaml",
            ".github/workflows/fastlane-ci.yml",
            ".github/workflows/lint.yml",
            ".github/workflows/quality-and-test.yml",
            ".github/workflows/test.yml",
            ".github/workflows/typecheck.yml",
        ]


class TestRunAct:
    def test_pass(self):
        with patch("subprocess.run", return_value=_cp(0, stdout=_JOB_OK)):
            assert run_act("pull_request") == PreflightResult.PASS

    def test_fail(self):
        with patch("subprocess.run", return_value=_cp(1)):
            assert run_act("pull_request") == PreflightResult.FAIL

    def test_no_stages_without_entrypoint_is_not_validated(self, tmp_path, monkeypatch):
        """No pull_request stages AND no dispatch gate -> act ran nothing. That
        must not block the push (#205), but it is not a pass either (#242)."""
        monkeypatch.chdir(tmp_path)  # no .github/workflows here
        out = "Error: Could not find any stages to run. View the valid jobs with `act --list`."
        with patch("subprocess.run", return_value=_cp(1, stdout=out)):
            result = run_act("pull_request")
        assert result is not PreflightResult.PASS, "act ran no job but preflight passed"
        assert result == PreflightResult.NOT_VALIDATED


# `act --list` table output. The job id lives under the `Job ID` column; it is
# NOT always `primary` — for a typical migrated repo it's whatever the original
# job was called (here, `test`). Preflight must discover it, not assume it.
_ACT_LIST_TEST_JOB = (
    "Stage  Job ID  Job name  Workflow name  Workflow file  Events\n"
    "0      test    test      ci             ci.yml         workflow_dispatch\n"
)
_ACT_LIST_TWO_JOBS = (
    "Stage  Job ID  Job name  Workflow name  Workflow file  Events\n"
    "0      lint    lint      ci             ci.yml         workflow_dispatch\n"
    "0      test    test      ci             ci.yml         workflow_dispatch\n"
)
_ACT_LIST_EMPTY = "Stage  Job ID  Job name  Workflow name  Workflow file  Events\n"


class TestListJobs:
    """`list_jobs` parses real job ids out of the `act --list` table so the
    dispatch fallback never has to guess (`primary` was a wrong guess: defect 1)."""

    def test_parses_single_job_id(self):
        with patch("subprocess.run", return_value=_cp(0, stdout=_ACT_LIST_TEST_JOB)) as run_m:
            assert list_jobs("workflow_dispatch", ".github/workflows/ci.yml") == ["test"]

        assert run_m.call_args.args[0][:4] == [
            "act",
            "workflow_dispatch",
            "--list",
            "--env-file",
        ]
        assert run_m.call_args.args[0][4] == os.devnull

    def test_parses_multiple_job_ids(self):
        with patch("subprocess.run", return_value=_cp(0, stdout=_ACT_LIST_TWO_JOBS)):
            assert list_jobs("workflow_dispatch", ".github/workflows/ci.yml") == [
                "lint",
                "test",
            ]

    def test_empty_table_is_no_jobs(self):
        with patch("subprocess.run", return_value=_cp(0, stdout=_ACT_LIST_EMPTY)):
            assert list_jobs("workflow_dispatch", ".github/workflows/ci.yml") == []

    def test_no_stages_output_is_no_jobs(self):
        out = "Error: Could not find any stages to run."
        with patch("subprocess.run", return_value=_cp(1, stdout=out)):
            assert list_jobs("workflow_dispatch", ".github/workflows/ci.yml") == []

    def test_invocation_failure_is_distinct_from_no_jobs(self):
        with patch("subprocess.run", return_value=_cp(1, stdout="daemon unavailable")):
            assert list_jobs("workflow_dispatch", ".github/workflows/ci.yml") is None


class TestDispatchFallback:
    """workflow_dispatch-only repos (migrated by `mcli ci migrate`) have no
    pull_request stages. Rather than hollow-pass, preflight must discover the
    real ci.yml job id(s) via `act --list` and run them via workflow_dispatch so
    it actually validates the gates."""

    _NO_STAGES = "Error: Could not find any stages to run."

    def _with_ci_yml(self, tmp_path, monkeypatch):
        wf = tmp_path / ".github" / "workflows"
        wf.mkdir(parents=True)
        (wf / "ci.yml").write_text("name: ci\non:\n  workflow_dispatch:\n")
        monkeypatch.chdir(tmp_path)

    def test_dispatch_uses_discovered_job_not_primary(self, tmp_path, monkeypatch):
        """Defect 1: the dispatch run must target the real job id from
        `act --list` (`test`), never the hardcoded `primary`."""
        self._with_ci_yml(tmp_path, monkeypatch)
        with (
            patch("mcli.workflow.ci.act_runner.list_jobs", return_value=["test"]) as list_m,
            # 1st run: pull_request -> no stages; 2nd run: dispatch -> exit 0.
            patch(
                "subprocess.run",
                side_effect=[_cp(1, stdout=self._NO_STAGES), _cp(0, stdout=_JOB_OK)],
            ) as run_m,
        ):
            assert run_act("pull_request") == PreflightResult.PASS
        list_m.assert_called_once()
        dispatch_cmd = run_m.call_args_list[1].args[0]
        assert "workflow_dispatch" in dispatch_cmd
        assert "-j" in dispatch_cmd and "test" in dispatch_cmd
        assert "primary" not in dispatch_cmd

    def test_no_stages_then_dispatch_passes(self, tmp_path, monkeypatch):
        self._with_ci_yml(tmp_path, monkeypatch)
        with (
            patch("mcli.workflow.ci.act_runner.list_jobs", return_value=["test"]),
            patch(
                "subprocess.run",
                side_effect=[_cp(1, stdout=self._NO_STAGES), _cp(0, stdout=_JOB_OK)],
            ),
        ):
            assert run_act("pull_request") == PreflightResult.PASS

    def test_no_stages_then_dispatch_fails(self, tmp_path, monkeypatch):
        self._with_ci_yml(tmp_path, monkeypatch)
        with (
            patch("mcli.workflow.ci.act_runner.list_jobs", return_value=["test"]),
            patch(
                "subprocess.run",
                side_effect=[
                    _cp(1, stdout=self._NO_STAGES),
                    _cp(1, stdout="3 tests failed"),
                ],
            ),
        ):
            assert run_act("pull_request") == PreflightResult.FAIL

    def test_dispatch_no_stages_despite_listed_job_is_fail(self, tmp_path, monkeypatch):
        """Defect 2: if `act --list` shows a job but the dispatch run still says
        'could not find any stages' (e.g. wrong `-j` / act ran nothing), that is a
        FAILURE, not a hollow pass. Green must mean a job actually executed."""
        self._with_ci_yml(tmp_path, monkeypatch)
        with (
            patch("mcli.workflow.ci.act_runner.list_jobs", return_value=["test"]),
            patch(
                "subprocess.run",
                side_effect=[
                    _cp(1, stdout=self._NO_STAGES),
                    _cp(1, stdout=self._NO_STAGES),
                ],
            ),
        ):
            assert run_act("pull_request") == PreflightResult.FAIL

    def test_genuinely_no_jobs_is_not_validated(self, tmp_path, monkeypatch):
        """If `act --list` shows the dispatch entrypoint has NO jobs at all, no
        job ran, so the gate must not claim a pass (#242)."""
        self._with_ci_yml(tmp_path, monkeypatch)
        with (
            patch("mcli.workflow.ci.act_runner.list_jobs", return_value=[]),
            patch("subprocess.run", side_effect=[_cp(1, stdout=self._NO_STAGES)]) as run_m,
        ):
            result = run_act("pull_request")
        assert result is not PreflightResult.PASS, "act ran no job but preflight passed"
        assert result == PreflightResult.NOT_VALIDATED
        # only the initial pull_request probe ran; no dispatch run attempted.
        assert run_m.call_count == 1

    def test_job_discovery_failure_cannot_hollow_pass(self, tmp_path, monkeypatch):
        self._with_ci_yml(tmp_path, monkeypatch)
        with (
            patch("mcli.workflow.ci.act_runner.list_jobs", return_value=None),
            patch("subprocess.run", side_effect=[_cp(1, stdout=self._NO_STAGES)]),
        ):
            assert run_act("pull_request") == PreflightResult.FAIL


class TestDispatchOnlyTestWorkflow:
    """#242 reproduction: a repo whose only workflow is a workflow_dispatch-only
    `test.yml` (legal-plugins). act itself is mocked at subprocess.run, in call
    order: pull_request run, `act workflow_dispatch --list -W`, dispatch run."""

    _NO_STAGES = "Error: Could not find any stages to run."
    _TEST_YML = (
        "name: test\non: workflow_dispatch\njobs:\n  test:\n"
        "    runs-on: ubuntu-latest\n    steps:\n      - run: make test\n"
    )
    _LIST = (
        "Stage  Job ID  Job name  Workflow name  Workflow file  Events\n"
        "0      test    test      test           test.yml       workflow_dispatch\n"
    )

    def _repo(self, tmp_path, monkeypatch):
        wf = tmp_path / ".github" / "workflows"
        wf.mkdir(parents=True)
        (wf / "test.yml").write_text(self._TEST_YML)
        monkeypatch.chdir(tmp_path)

    def test_runs_the_dispatch_job_and_passes(self, tmp_path, monkeypatch, capsys):
        self._repo(tmp_path, monkeypatch)
        with patch(
            "subprocess.run",
            side_effect=[
                _cp(1, stdout=self._NO_STAGES),
                _cp(0, stdout=self._LIST),
                _cp(0, stdout=_JOB_OK),
            ],
        ) as run_m:
            assert run_act("pull_request") == PreflightResult.PASS
        assert run_m.call_count == 3, "the dispatch job was never run"
        dispatch_cmd = run_m.call_args_list[2].args[0]
        assert dispatch_cmd[:2] == ["act", "workflow_dispatch"]
        assert ".github/workflows/test.yml" in dispatch_cmd
        assert dispatch_cmd[dispatch_cmd.index("-j") + 1] == "test"
        assert "workflow_dispatch" in capsys.readouterr().out  # says which event ran

    def test_dispatch_job_failure_blocks(self, tmp_path, monkeypatch):
        self._repo(tmp_path, monkeypatch)
        with patch(
            "subprocess.run",
            side_effect=[
                _cp(1, stdout=self._NO_STAGES),
                _cp(0, stdout=self._LIST),
                _cp(1, stdout="FAILED tests/test_x.py::test_y"),
            ],
        ):
            assert run_act("pull_request") == PreflightResult.FAIL

    def test_only_deploy_workflows_is_not_validated(self, tmp_path, monkeypatch, capsys):
        """A deploy workflow is never run as a gate; with nothing else, no job
        ran, so the result is NOT_VALIDATED — never PASS."""
        wf = tmp_path / ".github" / "workflows"
        wf.mkdir(parents=True)
        (wf / "fly-deploy.yml").write_text("name: deploy\non: workflow_dispatch\n")
        monkeypatch.chdir(tmp_path)
        with patch("subprocess.run", side_effect=[_cp(1, stdout=self._NO_STAGES)]) as run_m:
            result = run_act("pull_request")
        assert result is not PreflightResult.PASS, "act ran no job but preflight passed"
        assert result == PreflightResult.NOT_VALIDATED
        assert run_m.call_count == 1  # the deploy workflow was not touched
        assert "nothing was validated" in capsys.readouterr().out.lower()


class TestRunActDockerRateLimit:
    """Docker Hub rate limits are retried, then treated as cannot-validate."""

    _RL = (
        "Error response from daemon: toomanyrequests: You have reached your "
        "unauthenticated pull rate limit. https://www.docker.com/increase-rate-limit"
    )

    def test_rate_limit_exhausted_is_unreachable(self):
        # every attempt hits the rate limit -> UNREACHABLE (not FAIL), so the gate
        # does not block the push.
        with (
            patch("subprocess.run", return_value=_cp(1, stdout=self._RL)) as m,
            patch("time.sleep"),
        ):
            assert run_act("pull_request", retries=2, backoff=(0, 0)) == PreflightResult.UNREACHABLE
        assert m.call_count == 3  # initial + 2 retries

    def test_rate_limit_then_success_on_retry(self):
        seq = [_cp(1, stdout=self._RL), _cp(0, stdout=_JOB_OK)]
        with patch("subprocess.run", side_effect=seq), patch("time.sleep"):
            assert run_act("pull_request", retries=2, backoff=(0, 0)) == PreflightResult.PASS

    def test_real_failure_is_not_retried(self):
        with (
            patch("subprocess.run", return_value=_cp(1, stdout="3 tests failed")) as m,
            patch("time.sleep"),
        ):
            assert run_act("pull_request") == PreflightResult.FAIL
        assert m.call_count == 1


class TestNativeGate:
    def test_available_true_when_the_database_lists_the_target(self):
        # The probe goal never exists, so make exits 1 or 2 even when it works.
        db = "# Files\nci-native: ci-env\n\tmake ci-native-steps\n"
        with patch("subprocess.run", return_value=_cp(2, db)):
            assert native_gate_available() is True

    def test_available_false_when_target_missing(self):
        with patch("subprocess.run", return_value=_cp(2, "# Files\nother:\n")):
            assert native_gate_available() is False

    def test_a_prerequisite_without_a_rule_is_not_a_gate(self):
        db = "# Not a target:\nci-native:\n#  Implicit rule search has not been done.\n"
        with patch("subprocess.run", return_value=_cp(2, db)):
            assert native_gate_available() is False

    @pytest.mark.skipif(shutil.which("make") is None, reason="needs GNU make on PATH")
    def test_available_does_not_execute_a_make_recipe(self, tmp_path, monkeypatch):
        # `make -n` still EXECUTES recipe lines that contain $(MAKE). EV_Outlet's
        # ci-native is `flutter_shards.py exclusive -- $(MAKE) ci-native-steps`,
        # so the probe started a real gate that blocked on the machine lock, hit
        # the 30 s timeout, reported "no native gate" and fell back to a 4-shard
        # act run beside the native ones; the probe's child was left orphaned.
        marker = tmp_path / "recipe-ran"
        (tmp_path / "Makefile").write_text(
            f"ci-native:\n\ttouch {marker} && $(MAKE) --no-print-directory steps\n"
            "steps:\n\t@true\n"
        )
        monkeypatch.chdir(tmp_path)
        assert native_gate_available() is True
        assert not marker.exists()

    def test_available_false_for_a_real_makefile_without_the_target(self, tmp_path, monkeypatch):
        (tmp_path / "Makefile").write_text("other:\n\t@true\n")
        monkeypatch.chdir(tmp_path)
        assert native_gate_available() is False

    def test_available_false_without_a_makefile(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        assert native_gate_available() is False

    def test_available_false_when_make_missing(self):
        with patch("subprocess.run", side_effect=FileNotFoundError()):
            assert native_gate_available() is False

    def test_run_native_pass(self):
        with patch("subprocess.run", return_value=_cp(0)):
            assert run_native() == PreflightResult.PASS

    def test_run_native_fail(self):
        with patch("subprocess.run", return_value=_cp(1)):
            assert run_native() == PreflightResult.FAIL

    def test_run_native_drops_git_hook_env(self, monkeypatch):
        # A pre-push hook runs with GIT_DIR pointing at the pushed repo. Tools
        # inside the gate that shell out to git for their own checkout (Flutter
        # computes its SDK version with `git describe`) must not inherit it.
        monkeypatch.setenv("GIT_DIR", "/repo/.git")
        monkeypatch.setenv("GIT_WORK_TREE", "/repo")
        monkeypatch.setenv("GIT_INDEX_FILE", "/repo/.git/index")
        monkeypatch.setenv("KEEP_ME", "1")
        with patch("subprocess.run", return_value=_cp(0)) as run:
            run_native()
        env = run.call_args.kwargs["env"]
        assert "GIT_DIR" not in env
        assert "GIT_WORK_TREE" not in env
        assert "GIT_INDEX_FILE" not in env
        assert env["KEEP_ME"] == "1"

    def test_run_act_drops_git_hook_env(self, monkeypatch):
        monkeypatch.setenv("GIT_DIR", "/repo/.git")
        with patch("subprocess.run", return_value=_cp(0, _JOB_OK)) as run:
            run_act()
        assert all("GIT_DIR" not in c.kwargs["env"] for c in run.call_args_list)


class TestPreflight:
    def test_prefers_native_gate_over_act(self):
        # When a native `make ci-native` exists, run it and SKIP act entirely.
        with (
            patch("mcli.workflow.ci.act_runner.native_gate_available", return_value=True),
            patch(
                "mcli.workflow.ci.act_runner.run_native",
                return_value=PreflightResult.PASS,
            ),
            patch("mcli.workflow.ci.act_runner.probe") as probe_m,
            patch("mcli.workflow.ci.act_runner.run_act") as act_m,
        ):
            assert preflight("o/r") == PreflightResult.PASS
            probe_m.assert_not_called()
            act_m.assert_not_called()

    def test_native_fail_blocks(self):
        with (
            patch("mcli.workflow.ci.act_runner.native_gate_available", return_value=True),
            patch(
                "mcli.workflow.ci.act_runner.run_native",
                return_value=PreflightResult.FAIL,
            ),
        ):
            assert preflight("o/r") == PreflightResult.FAIL

    def test_falls_back_to_act_without_native_gate(self):
        with (
            patch("mcli.workflow.ci.act_runner.native_gate_available", return_value=False),
            patch("mcli.workflow.ci.act_runner.probe", return_value=True),
            patch("mcli.workflow.ci.act_runner.run_act", return_value=PreflightResult.PASS),
        ):
            assert preflight("o/r") == PreflightResult.PASS

    def test_act_passes(self):
        with (
            patch("mcli.workflow.ci.act_runner.native_gate_available", return_value=False),
            patch("mcli.workflow.ci.act_runner.probe", return_value=True),
            patch("mcli.workflow.ci.act_runner.run_act", return_value=PreflightResult.PASS),
        ):
            assert preflight("o/r") == PreflightResult.PASS

    def test_act_fails_blocks(self):
        with (
            patch("mcli.workflow.ci.act_runner.native_gate_available", return_value=False),
            patch("mcli.workflow.ci.act_runner.probe", return_value=True),
            patch("mcli.workflow.ci.act_runner.run_act", return_value=PreflightResult.FAIL),
        ):
            assert preflight("o/r") == PreflightResult.FAIL

    def test_unreachable_with_runner_is_unreachable(self):
        # Fallback to runner is handled by the CLI layer; preflight reports UNREACHABLE.
        with (
            patch("mcli.workflow.ci.act_runner.native_gate_available", return_value=False),
            patch("mcli.workflow.ci.act_runner.probe", return_value=False),
        ):
            assert preflight("o/r") == PreflightResult.UNREACHABLE


class TestNoJobRanIsNeverPass:
    """#247: exit 0 is not evidence. A pass needs act to report ≥1 job that ran
    and succeeded (`🏁  Job succeeded`), and no job that failed."""

    def test_exit0_with_no_job_output_is_not_pass(self, tmp_path, monkeypatch, capsys):
        monkeypatch.chdir(tmp_path)  # no dispatch gate to fall back to
        with patch("subprocess.run", return_value=_cp(0, stdout=_DOCKER_HOST_ONLY)):
            result = run_act("pull_request")
        assert result is not PreflightResult.PASS, "act ran no job but preflight passed"
        assert result == PreflightResult.NOT_VALIDATED
        assert "no job ran" in capsys.readouterr().out.lower()

    def test_exit0_with_job_succeeded_is_pass(self):
        with patch("subprocess.run", return_value=_cp(0, stdout=_JOB_OK)):
            assert run_act("pull_request") == PreflightResult.PASS

    def test_exit0_with_a_failed_job_is_fail(self):
        with patch("subprocess.run", return_value=_cp(0, stdout=_JOB_OK + _JOB_FAILED)):
            assert run_act("pull_request") == PreflightResult.FAIL

    def test_exit0_but_docker_daemon_unreachable_is_unreachable(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        out = (
            "Error: Cannot connect to the Docker daemon at unix:///var/run/docker.sock. "
            "Is the docker daemon running?\n"
        )
        with patch("subprocess.run", return_value=_cp(0, stdout=out)):
            assert run_act("pull_request") == PreflightResult.UNREACHABLE

    def test_skipped_pull_request_jobs_fall_back_to_dispatch_gate(self, tmp_path, monkeypatch):
        """The pull_request jobs were all skipped, so try the workflow_dispatch
        gate, exactly as for the 'no stages' case. A real job run there passes."""
        wf = tmp_path / ".github" / "workflows"
        wf.mkdir(parents=True)
        (wf / "elixir-ci.yml").write_text("name: ci\non: [pull_request, workflow_dispatch]\n")
        monkeypatch.chdir(tmp_path)
        with (
            patch("mcli.workflow.ci.act_runner.list_jobs", return_value=["test"]),
            patch(
                "subprocess.run",
                side_effect=[_cp(0, stdout=_DOCKER_HOST_ONLY), _cp(0, stdout=_JOB_OK)],
            ) as run_m,
        ):
            assert run_act("pull_request") == PreflightResult.PASS
        assert run_m.call_args_list[1].args[0][:2] == ["act", "workflow_dispatch"]

    def test_skipped_dispatch_jobs_are_not_validated(self, tmp_path, monkeypatch):
        """Every job skipped on pull_request AND on workflow_dispatch (e.g.
        `runs-on: self-hosted` with no -P mapping): nothing ran, so no pass."""
        wf = tmp_path / ".github" / "workflows"
        wf.mkdir(parents=True)
        (wf / "elixir-ci.yml").write_text("name: ci\non: [pull_request, workflow_dispatch]\n")
        monkeypatch.chdir(tmp_path)
        with (
            patch("mcli.workflow.ci.act_runner.list_jobs", return_value=["guard", "test"]),
            patch("subprocess.run", return_value=_cp(0, stdout=_DOCKER_HOST_ONLY)),
        ):
            result = run_act("pull_request")
        assert result is not PreflightResult.PASS, "act ran no job but preflight passed"
        assert result == PreflightResult.NOT_VALIDATED

    def test_cli_reports_no_pass_for_the_247_repro(self, tmp_path, monkeypatch):
        """End to end through `mcli ci preflight`: the exact #247 output must
        not print 'act passed' and must not exit 0."""
        from click.testing import CliRunner

        from mcli.workflow.ci.ci import ci

        monkeypatch.chdir(tmp_path)
        with (
            patch("mcli.workflow.ci.act_runner.native_gate_available", return_value=False),
            patch("mcli.workflow.ci.act_runner.probe", return_value=True),
            patch("mcli.workflow.ci.ci.current_repo_slug", return_value=None),
            patch("subprocess.run", return_value=_cp(0, stdout=_DOCKER_HOST_ONLY)),
        ):
            res = CliRunner().invoke(ci, ["preflight", "--lock-timeout", "5"])
        assert "act passed" not in res.output
        assert res.exit_code == 2, res.output


class TestRunnerNeutralCliOutcomes:
    def test_native_success_is_not_reported_as_act(self):
        from click.testing import CliRunner

        from mcli.workflow.ci.ci import ci

        with (
            patch("mcli.workflow.ci.ci.current_repo_slug", return_value=None),
            patch("mcli.workflow.ci.ci.preflight_fn", return_value=PreflightResult.PASS),
        ):
            result = CliRunner().invoke(ci, ["preflight"])
        assert result.exit_code == 0
        assert "Local CI gate passed" in result.output
        assert "act passed" not in result.output

    def test_native_failure_is_not_reported_as_act(self):
        from click.testing import CliRunner

        from mcli.workflow.ci.ci import ci

        with (
            patch("mcli.workflow.ci.ci.current_repo_slug", return_value=None),
            patch("mcli.workflow.ci.ci.preflight_fn", return_value=PreflightResult.FAIL),
        ):
            result = CliRunner().invoke(ci, ["preflight"])
        assert result.exit_code == 1
        assert "Local CI gate failed" in result.output
        assert "act failed" not in result.output

    def test_native_failure_refuses_pr_without_naming_act(self):
        from click.testing import CliRunner

        from mcli.workflow.ci.ci import ci

        with (
            patch("mcli.workflow.ci.ci.current_repo_slug", return_value=None),
            patch("mcli.workflow.ci.ci.preflight_fn", return_value=PreflightResult.FAIL),
            patch("mcli.workflow.ci.ci.subprocess.run") as run,
        ):
            result = CliRunner().invoke(ci, ["pr"])
        assert result.exit_code == 1
        assert "Local CI gate failed" in result.output
        assert "act failed" not in result.output
        run.assert_not_called()


class TestEventPayload:
    """act gives actions the payload `{}` unless it gets --eventpath, so
    gitleaks-action@v2 crashed on `eventJSON.repository.owner.login` (#233)."""

    _NO_STAGES = "Error: Could not find any stages to run."
    _REPOSITORY = {
        "name": "repo",
        "full_name": "owner/repo",
        "html_url": "https://github.com/owner/repo",
        "owner": {"login": "owner"},
    }

    @pytest.fixture(autouse=True)
    def _repo(self, tmp_path, monkeypatch):
        workflows = tmp_path / ".github" / "workflows"
        workflows.mkdir(parents=True)
        (workflows / "secret-scan.yml").write_text("on:\n  workflow_dispatch:\n")
        monkeypatch.chdir(tmp_path)
        # Keep the developer's own act config out of the test.
        monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "home" / ".config"))

    def _preflight(self, slug, results):
        """Run preflight with a fake act; return (result, [(command, payload)])."""
        pending = iter(results)
        calls = []
        self.paths = []

        def fake_act(cmd, **_kwargs):
            payload = None
            if "--eventpath" in cmd:
                path = Path(cmd[cmd.index("--eventpath") + 1])
                self.paths.append(path)
                payload = json.loads(path.read_text(encoding="utf-8"))
            calls.append((cmd, payload))
            outcome = next(pending)
            if isinstance(outcome, BaseException):
                raise outcome
            return outcome

        with (
            patch("mcli.workflow.ci.act_runner.native_gate_available", return_value=False),
            patch("mcli.workflow.ci.act_runner.probe", return_value=True),
            patch("mcli.workflow.ci.act_runner.act_lock") as lock,
            patch("mcli.workflow.ci.act_runner.list_jobs", return_value=["scan"]),
            patch("mcli.workflow.ci.act_runner.time.sleep"),
            patch("subprocess.run", side_effect=fake_act),
        ):
            lock.return_value.__enter__.return_value = True
            lock.return_value.__exit__.return_value = False
            return preflight(slug), calls

    def test_pull_request_payload_names_the_repository(self):
        result, calls = self._preflight("owner/repo", [_cp(0, stdout=_JOB_OK)])
        assert result == PreflightResult.PASS
        # Equality, not a subset: no invented PR number, SHA or commit list.
        assert [payload for _, payload in calls] == [{"repository": self._REPOSITORY}]

    def test_dispatch_fallback_payload_names_the_repository(self):
        result, calls = self._preflight(
            "owner/repo", [_cp(1, stdout=self._NO_STAGES), _cp(0, stdout=_JOB_OK)]
        )
        assert result == PreflightResult.PASS
        assert [cmd[1] for cmd, _ in calls] == ["pull_request", "workflow_dispatch"]
        assert [payload for _, payload in calls] == [{"repository": self._REPOSITORY}] * 2

    def test_payload_survives_a_rate_limit_retry(self):
        limited = _cp(1, stdout="toomanyrequests: pull rate limit")
        result, calls = self._preflight("owner/repo", [limited, _cp(0, stdout=_JOB_OK)])
        assert result == PreflightResult.PASS
        assert [payload for _, payload in calls] == [{"repository": self._REPOSITORY}] * 2

    def test_no_github_remote_passes_no_event_file(self):
        _, calls = self._preflight(None, [_cp(1, stdout=self._NO_STAGES), _cp(0, stdout=_JOB_OK)])
        assert len(calls) == 2
        assert all("--eventpath" not in cmd for cmd, _ in calls)

    def test_event_file_is_removed_after_the_run(self):
        self._preflight("owner/repo", [_cp(1)])
        assert len(self.paths) == 1
        assert not self.paths[0].parent.exists()

    def test_event_file_is_removed_when_act_is_interrupted(self):
        with pytest.raises(KeyboardInterrupt):
            self._preflight("owner/repo", [KeyboardInterrupt()])
        assert len(self.paths) == 1
        assert not self.paths[0].parent.exists()

    @pytest.mark.parametrize("line", ["-e my.json", "--eventpath=my.json", "--input suite=full"])
    def test_actrc_event_settings_are_not_overridden(self, line):
        """A command-line --eventpath beats .actrc and drops every input."""
        Path(".actrc").write_text(f"-P self-hosted=-self-hosted\n{line}\n")
        _, calls = self._preflight("owner/repo", [_cp(0, stdout=_JOB_OK)])
        assert "--eventpath" not in calls[0][0]

    def test_input_file_is_not_overridden(self):
        """act ignores `.input` when it gets --eventpath (runner.go, configure)."""
        Path(".input").write_text("suite=full\n")
        _, calls = self._preflight("owner/repo", [_cp(0, stdout=_JOB_OK)])
        assert "--eventpath" not in calls[0][0]

    def test_user_level_actrc_event_settings_are_not_overridden(self, tmp_path, monkeypatch):
        config = tmp_path / "xdg" / "act"
        config.mkdir(parents=True)
        (config / "actrc").write_text("--eventpath /tmp/my.json\n")
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
        _, calls = self._preflight("owner/repo", [_cp(0, stdout=_JOB_OK)])
        assert "--eventpath" not in calls[0][0]

    def test_unrelated_actrc_flags_keep_the_payload(self):
        Path(".actrc").write_text("# -e in a comment\n--env A=b\n--env-file x\n")
        _, calls = self._preflight("owner/repo", [_cp(0, stdout=_JOB_OK)])
        assert [payload for _, payload in calls] == [{"repository": self._REPOSITORY}]
