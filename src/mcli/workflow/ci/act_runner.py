"""Run `act` locally and classify the outcome for the PR gate."""

from __future__ import annotations

import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from enum import Enum
from pathlib import Path

from mcli.lib.constants import (
    ActEvent,
    ActOutputMarkers,
    DirNames,
    EnvVars,
    FileNames,
    NativeGateProbe,
)
from mcli.workflow.ci.act_lock import LOCK_TIMEOUT_ENV, act_lock, resolve_timeout

# Docker Hub returns these when the unauthenticated image-pull rate limit is hit.
# act surfaces them while pulling the runner image — this is an environment
# problem, NOT a test failure, so it must not hard-block a push.
_RATE_LIMIT_MARKERS = (
    "toomanyrequests",
    "you have reached your unauthenticated pull rate limit",
    "pull rate limit",
)

# act emits this when no job matches the requested event (e.g. a
# workflow_dispatch-only workflow queried for pull_request). That is not a
# failure (it must not block the push, #205), but it is not a pass either:
# run_act falls back to workflow_dispatch gates, and reports NOT_VALIDATED when
# no job ran at all (#242).
_NO_STAGES_MARKERS = ("could not find any stages to run",)

# act prints one of these per job it actually executed (runner/job_executor.go).
# Exit 0 alone is not evidence: when every job is skipped (an `if:` guard, or a
# `runs-on` act has no platform for) act runs nothing and still exits 0 (#247).
# A PASS therefore needs >=1 "Job succeeded" and no "Job failed".
_JOB_RESULT_RE = re.compile(ActOutputMarkers.JOB_RESULT_PATTERN)

# act or the container runtime could not be reached. An environment problem,
# not a test failure: classified UNREACHABLE when no job ran.
_DOCKER_UNREACHABLE_MARKERS = ActOutputMarkers.DOCKER_UNREACHABLE

# Backoff (seconds) between docker rate-limit retries; the last value repeats.
_RETRY_BACKOFF = (15, 45)
_MAX_RETRIES = 2

# Dispatch-only workflows that are safe and expected to run as local gates.
# A workflow file is a gate when its stem (split on "-", "_", ".") has a gate
# token and no side-effect token. Deploy, release, publish, build and audit
# workflows are never selected; neither is the dormant self-hosted fallback.
_WORKFLOW_DIR = Path(".github/workflows")
_DISPATCH_GATE_TOKENS = frozenset(
    {"ci", "test", "tests", "lint", "typecheck", "check", "checks", "scan", "security", "quality"}
)
_DISPATCH_SKIP_TOKENS = frozenset(
    {"deploy", "release", "publish", "build", "audit", "ops", "upload", "notify", "sync"}
)
_DISPATCH_SKIP_STEMS = frozenset({"self-hosted-ci"})

# Header label of the job-id column in `act --list` table output.
_JOB_ID_HEADER = "Job ID"


def _act_command(*args: str) -> list[str]:
    """Build an act command without implicitly loading the repository .env."""
    return ["act", *args, "--env-file", os.devnull]


class PreflightResult(Enum):
    PASS = "pass"  # act ran >=1 job and every job passed
    FAIL = "fail"
    UNREACHABLE = "unreachable"  # act cannot run here
    NOT_VALIDATED = "not_validated"  # act ran, but no job matched: nothing validated


def _is_docker_rate_limited(output: str) -> bool:
    low = (output or "").lower()
    return any(marker in low for marker in _RATE_LIMIT_MARKERS)


def _has_no_stages(output: str) -> bool:
    low = (output or "").lower()
    return any(marker in low for marker in _NO_STAGES_MARKERS)


def _job_results(output: str) -> tuple[int, int]:
    """(succeeded, failed) job counts from act's `🏁  Job …` result lines."""
    results = _JOB_RESULT_RE.findall(output or "")
    return (
        results.count(ActOutputMarkers.JOB_SUCCEEDED),
        results.count(ActOutputMarkers.JOB_FAILED),
    )


def _is_docker_unreachable(output: str) -> bool:
    low = (output or "").lower()
    return any(marker in low for marker in _DOCKER_UNREACHABLE_MARKERS)


def act_available() -> bool:
    return shutil.which("act") is not None


# Git exports these to every hook (`git rev-parse --local-env-vars`). They point
# at the repo being pushed, so a tool inside the gate that runs git on its own
# checkout reads the wrong repo: Flutter computes its SDK version with
# `git describe` and reports the pushed commit, which then fails any
# `environment: flutter:` constraint. The gate runs from the repo root, so
# git finds the right repo without them.
_GIT_HOOK_ENV = (
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_CONFIG",
    "GIT_CONFIG_PARAMETERS",
    "GIT_CONFIG_COUNT",
    "GIT_OBJECT_DIRECTORY",
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_IMPLICIT_WORK_TREE",
    "GIT_GRAFT_FILE",
    "GIT_INDEX_FILE",
    "GIT_NO_REPLACE_OBJECTS",
    "GIT_REPLACE_REF_BASE",
    "GIT_PREFIX",
    "GIT_SHALLOW_FILE",
    "GIT_COMMON_DIR",
)


def _gate_env() -> dict[str, str]:
    """The current environment without the repo-local variables git sets for hooks."""
    return {k: v for k, v in os.environ.items() if k not in _GIT_HOOK_ENV}


# Preferred over act when present: a repo-defined `make ci-native` target runs
# the same gates directly on the host toolchain. On Apple-silicon (and any host
# without nested-virt) act's amd64 emulation under podman is flaky for heavy
# jobs (container-vanish races, action-clone failures), so a native run is both
# faster and more reliable. Repos opt in simply by defining the target.
_NATIVE_GATE = "ci-native"


def native_gate_available() -> bool:
    """True if the repo defines a `make ci-native` target (preferred over act).

    Reads make's rule database instead of a dry run: `make -n ci-native` still
    EXECUTES every recipe line that contains $(MAKE). A gate wrapped as
    `lock-holder -- $(MAKE) steps` then really starts, blocks on its lock, hits
    the timeout, is reported as "no native gate" and leaves an orphan behind.
    """
    try:
        proc = subprocess.run(
            ["make", NativeGateProbe.MAKE_DB_FLAGS, NativeGateProbe.PROBE_GOAL],
            capture_output=True,
            text=True,
            timeout=30,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return False
    previous = ""
    for line in proc.stdout.splitlines():
        is_rule = line.startswith(f"{_NATIVE_GATE}:") and not line.startswith(f"{_NATIVE_GATE}:=")
        if is_rule and previous != NativeGateProbe.NOT_A_TARGET:
            return True
        previous = line
    return False


def run_native() -> PreflightResult:
    """Run the repo's native gate (`make ci-native`) on the host. PASS on exit 0,
    FAIL otherwise. Output streams straight to the terminal (these runs are long;
    no need to buffer)."""
    proc = subprocess.run(["make", _NATIVE_GATE], env=_gate_env())
    return PreflightResult.PASS if proc.returncode == 0 else PreflightResult.FAIL


def docker_running() -> bool:
    try:
        proc = subprocess.run(["docker", "info"], capture_output=True, timeout=30)
        return proc.returncode == 0
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return False


def probe() -> bool:
    """Can act actually run here? Needs the binary, a live docker daemon, and `act -l`."""
    if not act_available() or not docker_running():
        return False
    try:
        proc = subprocess.run(_act_command("-l"), capture_output=True, text=True, timeout=60)
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return False
    return proc.returncode == 0


def default_container_arch() -> str | None:
    """`--container-architecture` value for the host, or None to let act decide.

    On Apple Silicon, select native arm64 together with the multi-arch runner
    mapping added by build_act_command; native Linux needs no override.
    """
    if sys.platform == "darwin" and platform.machine() in ("arm64", "aarch64"):
        return "linux/arm64"
    return None


def _is_dispatch_gate(stem: str) -> bool:
    """True if a workflow file stem names a check (ci/test/lint/scan…), not a
    deploy/release/publish/build job."""
    stem = stem.lower()
    if stem in _DISPATCH_SKIP_STEMS:
        return False
    tokens = set(re.split(r"[-_.]", stem))
    return bool(tokens & _DISPATCH_GATE_TOKENS) and not tokens & _DISPATCH_SKIP_TOKENS


def dispatch_workflows() -> list[str]:
    """Return dispatch-only check workflows safe to run locally, sorted by path.

    The act-first migration preserved workflow filenames, so a real gate may be
    ``elixir-ci.yml``, ``test.yml`` or ``lint.yml`` rather than ``ci.yml``.
    Select by name token (see ``_DISPATCH_GATE_TOKENS``), and never select a
    deploy/release/publish/build workflow or the dormant self-hosted fallback.
    """
    if not _WORKFLOW_DIR.is_dir():
        return []
    paths = sorted((*_WORKFLOW_DIR.glob("*.yml"), *_WORKFLOW_DIR.glob("*.yaml")))
    return [path.as_posix() for path in paths if _is_dispatch_gate(path.stem)]


def list_jobs(event: str, workflow: str | None = None) -> list[str] | None:
    """Real job ids act would run for `event`, parsed from the `act --list` table.

    `act --list` prints a table whose first row is a header containing a `Job ID`
    column; each subsequent row is a runnable job. Returns job ids in table order
    (deduplicated). Returns ``[]`` when act lists no jobs for the event (including
    the "could not find any stages" no-op). Returns ``None`` when act cannot be
    invoked or listing fails, so callers cannot mistake an error for a green
    workflow with no jobs.
    """
    cmd = _act_command(event, "--list")
    if workflow is not None:
        cmd += ["-W", Path(workflow).as_posix()]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return None
    output = (proc.stdout or "") + (proc.stderr or "")
    if proc.returncode != 0:
        return [] if _has_no_stages(output) else None
    return _parse_job_ids(proc.stdout or "")


def _parse_job_ids(listing: str) -> list[str]:
    """Extract the `Job ID` column from `act --list` table output."""
    lines = [ln for ln in listing.splitlines() if ln.strip()]
    if not lines:
        return []
    header = lines[0]
    if _JOB_ID_HEADER not in header:
        return []
    # Columns are whitespace-separated; the job id is the second field in act's
    # fixed-order table (Stage, Job ID, Job name, ...).
    col = header.split().index(_JOB_ID_HEADER.split()[1]) - 1
    job_ids: list[str] = []
    for row in lines[1:]:
        fields = row.split()
        if len(fields) > col:
            jid = fields[col]
            if jid not in job_ids:
                job_ids.append(jid)
    return job_ids


def _act_config_files() -> list[Path]:
    """The actrc files act reads (cmd/root.go, configLocations).

    The per-user directory depends on the platform; a missing file is harmless,
    so every candidate is listed.
    """
    home = Path.home()
    config_dirs = [home / DirNames.CONFIG_DIR, home / DirNames.MACOS_CONFIG_DIR]
    for variable in (EnvVars.XDG_CONFIG_HOME, EnvVars.LOCALAPPDATA):
        if value := os.getenv(variable):
            config_dirs.append(Path(value))
    return [
        *(d / FileNames.ACT_USER_RC for d in config_dirs),
        home / FileNames.ACT_RC,
        Path(FileNames.ACT_RC),
    ]


def _user_sets_event() -> bool:
    """True if the user gives act an event file or inputs.

    Our `--eventpath` would override the first and make act ignore the second.
    """
    if Path(FileNames.ACT_INPUT).is_file():
        return True
    return any(
        re.match(ActEvent.USER_FLAGS_PATTERN, line)
        for path in _act_config_files()
        if path.is_file()
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines()
    )


@contextmanager
def _event_file(repo_slug: str | None) -> Iterator[str | None]:
    """Path of a temporary event payload for act.

    None without a GitHub repo, or when the user configured the event themselves.

    Without `--eventpath` act gives every action the payload `{}`, so an action
    that reads `repository.owner` crashes (gitleaks-action@v2, #233). act does not
    merge the file with anything. It holds only what the git remote proves: a PR
    number or commit list is unknown here and must not be invented.
    """
    if not repo_slug or _user_sets_event():
        yield None
        return
    owner, name = repo_slug.split("/", 1)
    payload = {
        "repository": {
            "name": name,
            "full_name": repo_slug,
            "html_url": ActEvent.REPO_URL.format(slug=repo_slug),
            "owner": {"login": owner},
        }
    }
    with tempfile.TemporaryDirectory(prefix=ActEvent.TEMP_DIR_PREFIX) as tmp:
        path = Path(tmp) / FileNames.ACT_EVENT_JSON
        path.write_text(json.dumps(payload), encoding="utf-8")
        yield str(path)


def build_act_command(
    event: str,
    workflow: str | None = None,
    job: str | None = None,
    arch: str | None = None,
    event_path: str | None = None,
) -> list[str]:
    cmd = _act_command(event)
    if event_path is not None:
        cmd += [ActEvent.PATH_FLAG, event_path]
    if workflow is not None:
        cmd += ["-W", Path(workflow).as_posix()]
    if job is not None:
        cmd += ["-j", job]
    if arch is not None:
        cmd += ["--container-architecture", arch]
        if arch == "linux/arm64":
            # Use act's full multi-arch runner on Apple Silicon. Emulating BEAM
            # and Dialyzer under QEMU is resource-heavy and prone to
            # compiler/PLT segfaults.
            cmd += ["--env", "RUNNER_ARCH=ARM64"]
            cmd += ["-P", "ubuntu-latest=catthehacker/ubuntu:act-20.04"]
    if Path(".secrets").exists():
        cmd += ["--secret-file", ".secrets"]
    return cmd


def _run_with_retries(
    cmd: list[str], retries: int, backoff: tuple[int, ...]
) -> tuple[PreflightResult, str]:
    """Run one act command, retrying on Docker Hub rate limits. Returns the
    classified result plus the combined output (so the caller can detect the
    'no stages' no-op and decide whether to fall back)."""
    attempt = 0
    while True:
        proc = subprocess.run(cmd, capture_output=True, text=True, env=_gate_env())
        output = (proc.stdout or "") + (proc.stderr or "")
        if output:
            sys.stdout.write(output if output.endswith("\n") else output + "\n")

        # No job matches this event (e.g. workflow_dispatch-only). run_act
        # decides whether a dispatch fallback exists.
        if proc.returncode != 0 and _has_no_stages(output):
            return PreflightResult.NOT_VALIDATED, output

        if proc.returncode != 0 and _is_docker_rate_limited(output):
            if attempt < retries:
                delay = backoff[min(attempt, len(backoff) - 1)]
                sys.stdout.write(
                    f"⚠️  Docker Hub rate limit (toomanyrequests); retrying in {delay}s "
                    f"(attempt {attempt + 1}/{retries})…\n"
                )
                time.sleep(delay)
                attempt += 1
                continue
            sys.stdout.write(
                "⚠️  Docker Hub still rate-limited after retries — cannot validate "
                "locally; allowing push (run `mcli ci preflight` again later).\n"
            )
            return PreflightResult.UNREACHABLE, output

        succeeded, failed = _job_results(output)
        if proc.returncode != 0 or failed:
            return PreflightResult.FAIL, output
        if succeeded:
            return PreflightResult.PASS, output

        # act exited 0 but reported no job result: nothing ran (#247).
        if _is_docker_unreachable(output):
            sys.stdout.write(
                "⚠️  act could not reach the container runtime (Docker/Podman) — "
                "no job ran; cannot validate locally.\n"
            )
            return PreflightResult.UNREACHABLE, output
        sys.stdout.write(
            "⚠️  act exited 0 but no job ran (no '🏁  Job succeeded' line): every job "
            "was skipped by an `if:` condition or an unsupported `runs-on`. This is "
            "NOT a pass.\n"
        )
        return PreflightResult.NOT_VALIDATED, output


def run_act(
    event: str = "pull_request",
    retries: int = _MAX_RETRIES,
    backoff: tuple[int, ...] = _RETRY_BACKOFF,
    repo_slug: str | None = None,
) -> PreflightResult:
    """Run act for `event` and classify the outcome.

    `repo_slug` (owner/name) fills the event payload; see `_event_file`.

    - exit 0 with >=1 ``🏁  Job succeeded`` line and no ``Job failed`` -> PASS.
    - exit 0 with no job result line (every job skipped by an ``if:`` or an
      unsupported ``runs-on``) -> not a pass: try the dispatch gates below,
      else NOT_VALIDATED (#247). If the runtime was unreachable -> UNREACHABLE.
    - non-zero whose output shows a Docker Hub pull rate limit
      (``toomanyrequests``) -> retried; if still limited, UNREACHABLE.
    - any other non-zero exit, or any ``Job failed`` line -> FAIL.

    Migrated repos are ``workflow_dispatch``-only, so the default
    ``pull_request`` event matches no jobs. Rather than hollow-pass, discover
    check workflows (ci/test/lint/scan…, see ``dispatch_workflows``) and run
    their real job ids via ``workflow_dispatch``. Deploy, release, publish and
    build workflows are never selected.

    A green result means act actually executed ≥1 job and every job passed. If
    ``act --list`` shows jobs but a run reports "could not find any stages"
    (i.e. act ran nothing), that is a FAILURE. If no job matched the event and
    no dispatch gate has a job, the result is NOT_VALIDATED — never PASS (#242).
    """
    with _event_file(repo_slug) as event_path:
        return _run_gates(event, retries, backoff, event_path)


def _run_gates(
    event: str, retries: int, backoff: tuple[int, ...], event_path: str | None
) -> PreflightResult:
    """Run `event`, then the dispatch gates when it matched no job (see `run_act`)."""
    arch = default_container_arch()
    result, output = _run_with_retries(
        build_act_command(event, arch=arch, event_path=event_path), retries, backoff
    )

    if result != PreflightResult.NOT_VALIDATED:
        return result

    # No job ran for the requested event (no stages, or every job skipped) —
    # try safe workflow_dispatch gates.
    workflows = dispatch_workflows()
    if not workflows:
        sys.stdout.write(
            f"⚠️  No '{event}' jobs and no ci/test/lint/scan workflow_dispatch "
            "workflow — nothing was validated.\n"
        )
        return PreflightResult.NOT_VALIDATED

    ran_job = False
    for workflow in workflows:
        jobs = list_jobs("workflow_dispatch", workflow)
        if jobs is None:
            sys.stdout.write(
                f"❌ Failed to discover workflow_dispatch jobs for {workflow}; "
                "the gate was not executed.\n"
            )
            return PreflightResult.FAIL
        if not jobs:
            sys.stdout.write(f"ℹ️  {workflow} has no workflow_dispatch jobs — skipping.\n")
            continue

        sys.stdout.write(
            f"ℹ️  No '{event}' job ran; running {workflow} {jobs} via workflow_dispatch…\n"
        )
        for job in jobs:
            result, output = _run_with_retries(
                build_act_command(
                    "workflow_dispatch",
                    workflow=workflow,
                    job=job,
                    arch=arch,
                    event_path=event_path,
                ),
                retries,
                backoff,
            )
            if result == PreflightResult.UNREACHABLE:
                return PreflightResult.UNREACHABLE
            # We KNOW this job exists (it came from `act --list`), so "no stages"
            # here means act ran nothing — a failure, not a no-op. Do not pass.
            if result == PreflightResult.FAIL or _has_no_stages(output):
                return PreflightResult.FAIL
            # A job act skipped (its `if:`, or `runs-on` act cannot serve) ran
            # nothing; only a job that really succeeded counts toward a pass.
            if result == PreflightResult.PASS:
                ran_job = True

    if not ran_job:
        sys.stdout.write(
            f"⚠️  No '{event}' job ran, and no workflow_dispatch job in "
            f"{', '.join(workflows)} ran either — nothing was validated.\n"
        )
        return PreflightResult.NOT_VALIDATED

    return PreflightResult.PASS


def preflight(
    repo_slug: str | None, event: str = "pull_request", lock_timeout: float | None = None
) -> PreflightResult:
    """Primary gate. PASS/FAIL if act can run; UNREACHABLE if act can't start here;
    NOT_VALIDATED if act ran but no job matched (nothing was validated).

    `repo_slug` (None without a github.com remote) names the repository in act's
    event payload; the runner fallback is orchestrated by the CLI layer based on
    runner_status.has_online_runner.

    Prefers a repo-defined native gate (`make ci-native`) over act: it runs the
    same checks on the host toolchain, avoiding act's flaky container emulation.

    The act run — and only the act run — is serialised machine-wide by
    `act_lock`, because every repo's act run drives the same container runtime.
    The native gate is host-local and stays unlocked, and `probe()` runs before
    the wait so a dead docker is UNREACHABLE immediately instead of after
    `lock_timeout` seconds. On lock timeout the gate reports UNREACHABLE (the
    established "cannot validate" state) rather than starting the second
    concurrent container run this lock exists to prevent.
    """
    if native_gate_available():
        sys.stdout.write("▶ Native CI gate found — running `make ci-native` (no act)…\n")
        return run_native()
    if not probe():
        return PreflightResult.UNREACHABLE
    with act_lock(timeout=lock_timeout) as acquired:
        if not acquired:
            sys.stdout.write(
                f"⚠️  Timed out after {resolve_timeout(lock_timeout):.0f}s waiting for the "
                "machine-wide act lock — another `mcli ci preflight` is still running act. "
                "Refusing to start a second concurrent container run; this push was NOT "
                "validated locally (re-run `mcli ci preflight` when the machine is idle, "
                f"or raise the wait with --lock-timeout / {LOCK_TIMEOUT_ENV}).\n"
            )
            return PreflightResult.UNREACHABLE
        return run_act(event, repo_slug=repo_slug)
