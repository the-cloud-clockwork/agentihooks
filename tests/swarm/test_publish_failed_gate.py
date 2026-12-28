from types import SimpleNamespace
from unittest.mock import patch

import pytest

from scripts.feature_checks import publish_failed_gate
from scripts.swarm import fresh_proof, publish
from scripts.swarm.store import SwarmError
from tests.swarm.test_landing import Bench, bench
from tests.swarm.test_publish import git, publication, repository

pytestmark = pytest.mark.unit
_fixtures = (bench, publication, repository)

CLEAN = "docs sanity: 0 hit(s), 3 held by the baseline, 0 private keyword(s) loaded"
SCANNER = f"print('ci_prepush: public page words', flush=True)\nprint({CLEAN!r}, file=sys.stderr, flush=True)\n"
FAILED_ABOVE_A_CLEAN_LAST_GATE = (
    "import sys\n"
    "print('ci_prepush: changelog fragments\\nchangelog.d/probe.md: starts with no heading')\n"
    "print('ci_prepush: changelog fragments took 0.10s')\n"
    "print('ci_prepush: ruff check\\n' + 'clean\\n' * 50 + 'ci_prepush: ruff check took 0.10s')\n"
    "print('ci_prepush: ruff format\\nWould reformat: probe.py', flush=True)\n"
    "print('probe.py: read twice', file=sys.stderr, flush=True)\n"
    "print('ci_prepush: ruff format took 0.10s')\n"
    f"{SCANNER}"
    "print('ci_prepush: public page words took 0.10s\\nci_prepush: the gate took 0.40s')\n"
    "print('ci_prepush: changelog fragments, ruff format failed; fix them, commit and run again before pushing.')\n"
    "sys.exit(1)\n"
)
NAMED = [
    "changelog fragments, ruff format",
    "ci_prepush: changelog fragments",
    "changelog.d/probe.md: starts with no heading",
    "ci_prepush: ruff format",
    "Would reformat: probe.py",
    "probe.py: read twice",
]
BROKEN_BEFORE_ITS_CLOSING_LINE = f"import sys\n{SCANNER}sys.exit('the check broke')\n"


def refusal(publication: SimpleNamespace, gate: str) -> str:  # noqa: F811
    root = publication.root
    (root / "scripts" / "ci_prepush" / "__main__.py").write_text(gate)
    git(root, "commit", "-qm", "Change the gate", "scripts/ci_prepush/__main__.py")
    with pytest.raises(SwarmError) as refused:
        publish.publish(
            "swarm", publication.agent, str(publication.repo), publication.ledger, "Change chosen", ["chosen.txt"]
        )
    assert git(root, "ls-remote", "origin", "refs/heads/engineer-test") == ""
    said, _, following = str(refused.value).partition("; Next: ")
    assert following == "agentihooks swarm swarm publish --message 'Change chosen' -- chosen.txt"
    return said.partition(" failed: ")[2]


@pytest.mark.feature("publish-names-failed-gate")
def test_a_refused_publish_names_each_failed_gate_with_its_findings(
    publication: SimpleNamespace,  # noqa: F811
) -> None:
    assert refusal(publication, FAILED_ABOVE_A_CLEAN_LAST_GATE).splitlines() == NAMED


@pytest.mark.feature("publish-names-failed-gate")
def test_a_check_that_names_no_failed_gate_is_shown_whole(
    publication: SimpleNamespace,  # noqa: F811
) -> None:
    assert refusal(publication, BROKEN_BEFORE_ITS_CLOSING_LINE).splitlines() == [
        "ci_prepush: public page words",
        CLEAN,
        "the check broke",
    ]


@pytest.mark.feature("publish-names-failed-gate")
def test_the_registered_check_fails_once_the_gate_is_unnamed_or_the_error_stream_stands_alone() -> None:
    check = fresh_proof.CHECKS["publish-failed-gate"]
    assert check is publish_failed_gate.named
    assert check()
    with patch.object(publish, "failed_gates", str.strip):
        assert not check()
    with patch.object(publish, "prepush", publish.execute):
        assert not check()


@pytest.mark.feature("publish-names-failed-gate")
def test_a_refused_landing_names_each_failed_gate_with_its_findings(bench: Bench) -> None:  # noqa: F811
    (bench.root / "scripts" / "ci_prepush" / "__main__.py").write_text(FAILED_ABOVE_A_CLEAN_LAST_GATE)
    git(bench.root, "commit", "-qm", "Change the gate", "scripts/ci_prepush/__main__.py")
    dev = bench.dev()

    with pytest.raises(SwarmError) as refused:
        bench.land()

    head = git(bench.root, "rev-parse", "HEAD")[:12]
    assert str(refused.value).splitlines() == [
        f"the prepush check is red on {head}, nothing was pushed; fix it on this rebased head:",
        *NAMED,
    ]
    assert bench.dev() == dev
