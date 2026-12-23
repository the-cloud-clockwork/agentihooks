"""Every text the package ships to an agent follows Fast to dev, gate at main: finished work reaches the integration
branch after the minimum, and only the release waits for the full suite."""

import re
from pathlib import Path

import pytest

from hooks.context import delivery_requirements
from scripts.swarm import prompt

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]
PACKAGE = ROOT / "profiles" / "package"
CI = PACKAGE / "manifestos" / "CI-MANIFESTO.md"
TITLE = "Fast to dev, gate at main"
HELD = re.compile(
    r"reader has read the diff|reader is answered|reader before the push|the grade of every change that lands"
    r"|land only when|voids the grade|grade that exact head|small(?:er)? deliver(?:y|ies) (?:need|require)s? checked isolation"
    r"|deploys nothing|smoke only — no deployment|images serve development only|wait for the promotion"
    r"|wait for the release that carries|gates on the current head before it lands|as soon as the branch checks pass"
    r"|(?:once|when) (?:its|the|that branch's) (?:branch )?checks are green, (?:with no|rebase)"
    r"|(?:once|when) (?:its|the|that branch's) branch(?:'s)? checks are green|with no pull request once its checks are green"
    r"|green branch checks|branch checks green|checks green, rebase|read its checks green|its checks pass there"
    r"|with its checks green|gates green on what|way in on green checks|straight to dev on green"
    r"|branch runs the promotion tier|before you land|the green head pushed|push the green head",
    re.IGNORECASE,
)
OLD = (
    "its checks pass there and one reader has read the diff",
    "as soon as the branch checks pass and the reader is answered",
    "Full Tests dispatch is also the grade of every change that lands on dev",
    "Land only when `coverage-ratchet` and `type-gate-tree (3.12)` are both success",
    "Small deliveries need checked isolation or outage evidence.",
    "A smaller delivery requires checked isolation from every active sibling",
    "default dev: floating image, deploys nothing",
    "merge into the integration branch → wait for the promotion → re-validate",
    "when the branch checks are green (the Proofs workflow's type gate",
    "Every push to the integration branch runs the promotion tier",
)
SLOWED = re.compile(
    r"both (?:reviews|reviewers|readers)|counts both names|spec-reader too|standards-reader and spec-reader"
    r"|ruling from the other reader|ruled findings|DELIVERY_MIN_FILES|small delivery (?:floor|needs)",
    re.IGNORECASE,
)
SLOW = (
    "The gate refuses it until the `standards-reader` and `spec-reader` sub-agents ran for its task",
    "Only a pull request needs spec-reader too",
    "the Claude Code gate that opens it counts both names",
    "write a short Handoff v2 document once both reviews closed",
    "**Both reviewers ran for the task.**",
    "any finding still open gets one ruling from the other reader",
    "Merge with the ruled findings, file the spec finding as a follow-up",
    "`AGENTIHOOKS_DELIVERY_MIN_FILES`",
    "small delivery needs checked sibling evidence or an evidenced outage",
)
POINTS = (
    "goes to the integration branch at once",
    "by direct push where the repository allows it",
    "lint, format, the type gate and the tests of what changed",
    "No review round, full suite, coverage grade or window holds it back",
    "keeps that way in, with the same minimum",
    "The user's own system runs the integration branch",
    "Nobody waits for a release to use a change",
    "The release branch is the gate",
    "skip whatever already passed on the integration branch for the same tree",
    "A red full suite holds the release only",
)
FLOORS = (
    "Direct `git push` to `main`/`master`",
    "**Promotion merges are CI's.**",
    "Live Patching Forbidden (HARD FLOOR)",
    "no test runs on the workstation",
    "Secrets written to code files",
)


def _flat(text: str) -> str:
    return " ".join(text.split())


def _held(text: str) -> list[str]:
    return HELD.findall(_flat(text).replace("`", ""))


def _shipped() -> list[Path]:
    package = [file for kind in ("*.md", "evals.json") for file in PACKAGE.rglob(kind)]
    return [ROOT / "CLAUDE.md", ROOT / "docs" / "reference" / "delivery-tiers.md", *package]


def _spoken() -> list[Path]:
    apart = {"research", "sonar-gate.md"}
    docs = [page for page in (ROOT / "docs").rglob("*.md") if not apart.intersection(page.relative_to(ROOT).parts)]
    code = [file for folder in ("scripts/swarm", "scripts/gates") for file in (ROOT / folder).rglob("*.py")]
    page = ROOT / "scripts" / "swarm_ledger" / "tooltips.js"
    return [*_shipped(), *docs, *code, page, ROOT / "hooks" / "config.py"]


def _slowed(text: str) -> list[str]:
    return SLOWED.findall(_flat(text).replace("`", ""))


def _section() -> str:
    text = CI.read_text()
    assert f"### {TITLE}\n" in text
    return _flat(text.split(f"### {TITLE}\n", 1)[1].split("\n## ", 1)[0].split("\n### ", 1)[0])


@pytest.mark.feature("fast-to-dev-gate-at-main")
@pytest.mark.parametrize("sentence", OLD)
def test_the_scan_finds_each_old_demand(sentence: str) -> None:
    assert _held(sentence)


@pytest.mark.feature("fast-to-dev-gate-at-main")
def test_no_shipped_text_holds_finished_work_back_from_dev() -> None:
    files = _shipped()
    found = {str(file.relative_to(ROOT)): hits for file in files if (hits := _held(file.read_text()))}

    assert len(files) > 50
    assert found == {}


@pytest.mark.feature("fast-to-dev-gate-at-main")
@pytest.mark.parametrize("sentence", SLOW)
def test_the_scan_finds_each_two_reader_and_size_floor_demand(sentence: str) -> None:
    assert _slowed(sentence)


@pytest.mark.feature("fast-to-dev-gate-at-main")
def test_no_text_asks_for_two_readers_or_a_smallest_size() -> None:
    files = _spoken()
    found = {str(file.relative_to(ROOT)): hits for file in files if (hits := _slowed(file.read_text()))}

    assert len(files) > 200
    assert found == {}


@pytest.mark.feature("fast-to-dev-gate-at-main")
@pytest.mark.parametrize("autonomy", ["delegate", "full", "assist", "manual"])
@pytest.mark.parametrize("kind", ["code", "ci", "ops", "tune", "troubleshoot", "research"])
def test_no_opening_prompt_holds_finished_work_back_from_dev(kind: str, autonomy: str) -> None:
    lane = "ci" if kind == "ci" else "eng"
    task = {"id": "t1", "title": "x", "kind": kind, "phase": "p1"}

    assert _held(prompt.build("sw", "/repo", lane, "engineer@a1b2c3-0001", task, autonomy=autonomy)) == []


@pytest.mark.feature("fast-to-dev-gate-at-main")
def test_the_session_notice_asks_for_no_minimum_size() -> None:
    notice = delivery_requirements.render(100)

    assert _held(notice) == []
    assert "MIN_FILES" not in notice and "at once" in notice


@pytest.mark.feature("fast-to-dev-gate-at-main")
def test_the_branch_model_states_the_rule() -> None:
    section = _section()

    assert [point for point in POINTS if point not in section] == []
    assert CI.read_text().index("## 3. Branch Model") < CI.read_text().index(f"### {TITLE}")
    assert CI.read_text().index(f"### {TITLE}") < CI.read_text().index("## 3.1 ")


@pytest.mark.feature("fast-to-dev-gate-at-main")
def test_the_floors_stay() -> None:
    text = _flat(CI.read_text())

    assert [floor for floor in FLOORS if floor not in text] == []


@pytest.mark.feature("fast-to-dev-gate-at-main")
@pytest.mark.parametrize(
    "path",
    ["rules/delivery-tiers.md", "roles/engineer/.claude/skills/swarm-engineer/SKILL.md", "templates/ci/README.md"],
)
def test_the_texts_that_repeat_the_rule_point_at_it(path: str) -> None:
    assert TITLE in _flat((PACKAGE / path).read_text())
