import re
from typing import Any

import pytest

from scripts.swarm import cli
from tests.swarm.test_cli import env as env
from tests.swarm.test_cli import run


@pytest.mark.feature("swarm-status-no-judged-line")
def test_status_prints_the_findings_counts_and_no_judged_line_after_a_verdict(
    env: Any, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    run("sw", "create", "--repo", "/repo")
    judged = cli.health.Finding("stale claim", "t1", "no progress for 40 minutes", ("quiet",), "30 minutes", 40)
    other = cli.health.Finding("stale claim", "t2", "no progress for 40 minutes", ("quiet",), "30 minutes", 40)
    monkeypatch.setattr(cli.health, "findings", lambda *a: [judged, other])
    run("sw", "status")
    capsys.readouterr()
    cli.verdict_store(env[0], "sw").judge("stale-claim/t1", "false-positive", "on checks", "master@a1b2c3-0001", 1)
    run("sw", "status")
    lines = capsys.readouterr().out.splitlines()
    assert "findings  stale claim 1" in lines
    assert not [line for line in lines if line.startswith("false positives") or re.search(r"\d+ of \d+ judged", line)]
