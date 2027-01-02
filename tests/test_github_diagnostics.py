import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock

import pytest

from scripts import github_diagnostics
from scripts.swarm import github_reads, naming


@pytest.mark.feature("github-refusal-headers-and-diagnostic-ceiling")
def test_concurrent_scan_is_limited_and_the_first_slot_expires(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(github_reads, "home", lambda: tmp_path)
    agent = naming.build("engineer", "123456", 1)
    command = ["gh", "api", "repos/o/r/actions/runs/42/jobs"]
    with ThreadPoolExecutor(28) as pool:
        refusals = list(pool.map(lambda _: github_diagnostics.admit(command, agent, 1000), range(4049)))
    assert refusals.count(None) == 300
    assert all("300" in refusal and "UTC" in refusal for refusal in refusals if refusal)
    assert github_diagnostics.admit(command, agent, 4599) is not None
    assert github_diagnostics.admit(command, agent, 4600) is None
    assert github_diagnostics.admit(command, naming.build("engineer", "123456", 2), 1000) is None


@pytest.mark.parametrize("endpoint", ["repos/o/r/actions/jobs/42/logs", "repos/o/r/actions/runs/42/jobs"])
@pytest.mark.feature("github-refusal-headers-and-diagnostic-ceiling")
def test_cached_diagnostics_do_not_repeat_the_request(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, endpoint: str
) -> None:
    monkeypatch.setattr(github_reads, "home", lambda: tmp_path)
    monkeypatch.setenv("GH_TOKEN", "fixture")
    agent = naming.build("engineer", "123456", 1)
    request = Mock(return_value=subprocess.CompletedProcess([], 0, "recorded answer"))
    monkeypatch.setattr(github_reads, "rest", request)
    assert github_diagnostics.read(endpoint, agent, False, ["api", endpoint], {}) == "recorded answer"
    assert github_diagnostics.read(endpoint, agent, True, ["api", endpoint], {}) == "recorded answer"
    assert request.call_count == 1


@pytest.mark.feature("github-refusal-headers-and-diagnostic-ceiling")
def test_cached_only_miss_and_paginated_scans_make_no_request(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(github_reads, "home", lambda: tmp_path)
    endpoint = "repos/o/r/actions/jobs/42/logs"
    with pytest.raises(ValueError, match="no GitHub request"):
        github_diagnostics.read(endpoint, "fixture", True, ["api", endpoint], {})
    refusal = github_diagnostics.admit(["gh", "api", endpoint, "--paginate"], "fixture", 1000)
    assert refusal is not None and "pagination refused" in refusal
