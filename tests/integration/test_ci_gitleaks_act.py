"""Real act run of gitleaks-action@v2 through `mcli ci preflight`'s runner (#233).

Opt-in, because it downloads the action and gitleaks: MCLI_RUN_ACT_TESTS=1.
It runs the job on the host, so it needs act and node but no container runtime.
"""

import os
import shutil
import subprocess

import pytest

from mcli.workflow.ci.act_runner import PreflightResult, run_act

pytestmark = [
    pytest.mark.integration,
    pytest.mark.slow,
    pytest.mark.skipif(
        not (os.getenv("MCLI_RUN_ACT_TESTS") and shutil.which("act") and shutil.which("node")),
        reason="set MCLI_RUN_ACT_TESTS=1 with act and node installed",
    ),
]

_WORKFLOW = """\
on: workflow_dispatch
jobs:
  scan:
    runs-on: self-hosted
    steps:
      - uses: actions/checkout@v4
      - uses: gitleaks/gitleaks-action@v2
        env:
          GITLEAKS_ENABLE_UPLOAD_ARTIFACT: "false"
"""


def test_gitleaks_action_reaches_the_scan(tmp_path, monkeypatch, capsys):
    workflows = tmp_path / ".github" / "workflows"
    workflows.mkdir(parents=True)
    (workflows / "secret-scan.yml").write_text(_WORKFLOW)
    (tmp_path / ".actrc").write_text("-P self-hosted=-self-hosted\n")
    monkeypatch.chdir(tmp_path)
    for args in (
        ["init", "-q"],
        ["add", "."],
        ["-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "init"],
    ):
        subprocess.run(["git", *args], check=True)

    result = run_act(repo_slug="gwicho38/mcli")

    output = capsys.readouterr().out
    assert "1 commits scanned" in output
    assert result == PreflightResult.PASS
