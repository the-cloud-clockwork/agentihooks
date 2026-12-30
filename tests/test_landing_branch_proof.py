import json
import subprocess
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest

from scripts import ci_prepush
from scripts.ci_budget import rate_limit
from tests.test_ci_prepush import _commit, _git, repo
from tests.test_ci_prepush_fresh_checks import (
    RUNS,
    TEST,
    Land,
    Row,
    _github,
    _head,
    _listed,
    check,
    land,
    push,
    refuse,
)

_fixtures = (repo, push, check, land, refuse)
pytestmark = pytest.mark.feature("landing-current-branch-proof")


def _runs(monkeypatch: pytest.MonkeyPatch, branch: str, own: list[Row], exact: list[Row]) -> list[str]:
    _github(monkeypatch, [*own, *exact])
    original = rate_limit.gh_api
    reads: list[str] = []

    def api(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        reads.append(args[0])
        if "/actions/workflows/" in args[0]:
            query = parse_qs(urlsplit(args[0]).query)
            rows = exact if "head_sha" in query else own if query.get("branch") == [branch] else []
            if "head_sha" in query:
                rows = [row for row in rows if row[1] == query["head_sha"][0]]
            return subprocess.CompletedProcess(args, 0, json.dumps({"workflow_runs": [*map(_listed, rows)]}).encode())
        return original(args, **kwargs)

    monkeypatch.setattr(rate_limit, "gh_api", api)
    return reads


@pytest.mark.feature("landing-current-branch-proof")
def test_a_generated_ref_proof_of_the_current_head_outranks_the_old_branch_red(
    push: Path, land: Land, monkeypatch: pytest.MonkeyPatch
) -> None:
    old = _head(push)
    _commit(push, {"scripts/alpha.py": "A = 2\n"}, "rebased tree")
    reads = _runs(monkeypatch, "eng/one", [(3, old, "failure", [TEST])], [(4, _head(push), "success", [TEST])])

    assert land(push) == ""
    assert any(f"head_sha={_head(push)}" in query for query in reads)


@pytest.mark.feature("landing-current-branch-proof")
def test_a_renamed_branch_reads_its_own_proof_and_keeps_changelog_upstream_naming(
    push: Path, land: Land, monkeypatch: pytest.MonkeyPatch
) -> None:
    _git(push, "update-ref", "refs/remotes/origin/eng/one", _head(push))
    _git(push, "branch", "--set-upstream-to=origin/eng/one")
    _git(push, "branch", "-m", "eng/two")
    _runs(monkeypatch, "eng/two", [(4, _head(push), "success", [TEST])], [])

    assert ci_prepush._fragment_branch(push, "base") == "eng/one"
    assert land(push) == ""


@pytest.mark.parametrize("conclusion,reason", [("failure", "red run"), (None, "has not ended")])
@pytest.mark.feature("landing-current-branch-proof")
def test_a_generated_ref_with_no_green_proof_still_refuses(
    push: Path, refuse: Land, monkeypatch: pytest.MonkeyPatch, conclusion: str | None, reason: str
) -> None:
    _runs(monkeypatch, "eng/one", [], [(4, _head(push), conclusion, [TEST])])

    assert reason in refuse(push)


@pytest.mark.feature("landing-current-branch-proof")
def test_a_missing_or_older_tree_on_another_ref_never_proves_the_current_head(
    push: Path, refuse: Land, monkeypatch: pytest.MonkeyPatch
) -> None:
    old = _head(push)
    _commit(push, {"scripts/alpha.py": "A = 2\n"}, "new tree")
    _runs(monkeypatch, "eng/one", [], [(4, old, "success", [TEST])])

    assert "no green run" in refuse(push)


@pytest.mark.feature("landing-current-branch-proof")
def test_a_newer_branch_red_outranks_an_older_generated_ref_green(
    push: Path, refuse: Land, monkeypatch: pytest.MonkeyPatch
) -> None:
    old = _head(push)
    _commit(push, {"scripts/alpha.py": "A = 2\n"}, "rebased tree")
    _runs(monkeypatch, "eng/one", [(5, old, "failure", [TEST])], [(4, _head(push), "success", [TEST])])

    assert f"red run {RUNS}/5" in refuse(push)


@pytest.mark.feature("landing-current-branch-proof")
def test_a_newer_generated_ref_red_of_the_same_head_outranks_the_branch_green(
    push: Path, refuse: Land, monkeypatch: pytest.MonkeyPatch
) -> None:
    head = _head(push)
    _runs(monkeypatch, "eng/one", [(3, head, "success", [TEST])], [(4, head, "failure", [TEST])])

    assert f"red run {RUNS}/4" in refuse(push)
