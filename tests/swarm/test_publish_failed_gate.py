import shlex
import sys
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


def long_gate(findings: int) -> str:
    return (
        "import sys\n"
        "print('ci_prepush: ruff check')\n"
        f"print('\\n'.join(f'probe.py:{{row}}: a finding' for row in range(1, {findings + 1})))\n"
        "print('ci_prepush: ruff check took 0.10s')\n"
        "print('ci_prepush: changelog fragments\\nchangelog.d/probe.md: starts with no heading')\n"
        "print('ci_prepush: changelog fragments took 0.10s', flush=True)\n"
        f"{SCANNER}"
        "print('ci_prepush: public page words took 0.10s')\n"
        "print('ci_prepush: ruff check, changelog fragments failed; fix them, commit and run again before pushing.')\n"
        "sys.exit(1)\n"
    )


def rows(first: int, last: int) -> list[str]:
    return [f"probe.py:{row}: a finding" for row in range(first, last + 1)]


HEADED = ["ruff check, changelog fragments", "ci_prepush: ruff check"]
NEXT_GATE = ["ci_prepush: changelog fragments", "changelog.d/probe.md: starts with no heading"]


def cut(left: int, last: int, command: str) -> list[str]:
    gap = f"... {left} lines left out, shown by: {command}"
    return [*HEADED, *rows(1, 19), gap, *rows(last - 19, last), *NEXT_GATE]


@pytest.mark.feature("publish-cuts-long-findings")
def test_a_refused_publish_shows_findings_at_the_limit_whole(
    publication: SimpleNamespace,  # noqa: F811
) -> None:
    assert refusal(publication, long_gate(39)).splitlines() == [*HEADED, *rows(1, 39), *NEXT_GATE]


@pytest.mark.feature("publish-cuts-long-findings")
@pytest.mark.parametrize("findings, left", [(40, 1), (1000, 961)])
def test_a_refused_publish_cuts_long_findings_and_still_shows_the_next_failed_gate(
    publication: SimpleNamespace,  # noqa: F811
    findings: int,
    left: int,
) -> None:
    said = refusal(publication, long_gate(findings)).splitlines()
    gate = publish.native_gate(publish.gate_python(publication.repo), publication.root, "engineer-test")
    assert said == cut(left, findings, shlex.join(gate))


@pytest.mark.feature("publish-cuts-long-findings")
def test_a_refused_landing_cuts_long_findings(bench: Bench) -> None:  # noqa: F811
    (bench.root / "scripts" / "ci_prepush" / "__main__.py").write_text(long_gate(1000))
    git(bench.root, "commit", "-qm", "Change the gate", "scripts/ci_prepush/__main__.py")

    with pytest.raises(SwarmError) as refused:
        bench.land()

    gate = shlex.join([sys.executable, "-m", "scripts.ci_prepush", "--landing"])
    assert str(refused.value).splitlines()[1:] == cut(961, 1000, gate)


@pytest.mark.feature("publish-cuts-long-findings")
def test_the_registered_check_fails_once_long_findings_are_shown_whole() -> None:
    check = fresh_proof.CHECKS["publish-long-findings"]
    assert check is publish_failed_gate.cut
    assert check()
    with patch.object(publish, "SHOWN", 1000):
        assert not check()
