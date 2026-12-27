"""The texts the package hands an agent send work in the two repositories that take it straight to dev, and leave any
other repository its own way in."""

import re
from pathlib import Path

import pytest

from scripts.swarm import prompt, tick

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]
PACKAGE = ROOT / "profiles" / "package"
GOLDEN = PACKAGE / "roles" / "master" / ".claude" / "rules" / "golden-rules.md"
OLD_PATH = re.compile(
    r"\b(?:one (?:merged |complete )?pull request|ships as one pull request"
    r"|back to [^.]{0,40} by (?:PR|pull request)|returns? by (?:a reviewed )?PR|open a draft pull request"
    r"|every change is a PR|through a worktree PR|a (?:fold-back )?PR into the integration branch that"
    r"|closed with a merged pull request|having them queue on green|review closes after (?:two|three) rounds"
    r"|one task per pull request|change per (?:PR|pull request)|its own PR|GitHub (?:rule [^.]{0,30})?demand)s?\b",
    re.IGNORECASE,
)
MASTER_CLOSES = re.compile(
    r"closed by the master|the master closes them|have the master close|asks? the master to close|: close task <id>"
    r"|, close this task|takes? only a (?:merged )?pull request for code"
    r"|closes a code task only on a merged pull request|the master closes a task landed"
    r"|asks you to close its task",
    re.IGNORECASE,
)
DIRECT = (
    "rules/worktrees.md",
    "skills/worktree/SKILL.md",
    "manifestos/CI-MANIFESTO.md",
    "manifestos/DEVELOPMENT-MANIFESTO.md",
    "manifestos/DELIVERY-REQUIREMENTS-MANIFESTO.md",
    "roles/engineer/.claude/skills/swarm-engineer/SKILL.md",
    "roles/cicd/.claude/skills/swarm-ci/SKILL.md",
)
TEARDOWN = tuple(
    path for path in DIRECT if not any(word in path for word in ("DEVELOPMENT", "DELIVERY", "skills/worktree"))
)


def _flat(path: Path) -> str:
    return " ".join(path.read_text().split())


def _texts() -> list[Path]:
    return [ROOT / "CLAUDE.md", *(file for file in PACKAGE.rglob("*.md") if file != GOLDEN)]


@pytest.mark.feature("dev-takes-a-direct-push")
def test_no_package_text_sends_a_dev_change_through_a_pull_request() -> None:
    files = _texts()
    found = {str(file.relative_to(ROOT)): hits for file in files if (hits := OLD_PATH.findall(_flat(file)))}

    assert len(files) > 50
    assert found == {}


@pytest.mark.feature("dev-takes-a-direct-push")
@pytest.mark.parametrize("path", DIRECT)
def test_the_texts_that_ship_a_change_name_the_direct_push(path: str) -> None:
    text = _flat(PACKAGE / path)

    assert re.search(r"direct push|git push origin HEAD:", text)
    assert re.search(r"no (?:PR|pull request)", text, re.IGNORECASE)
    assert "agentihooks and agentihooks-bundle" in text
    assert re.search(r"any other repository keeps its own way in", text, re.IGNORECASE)


@pytest.mark.feature("dev-takes-a-direct-push")
@pytest.mark.parametrize("path", TEARDOWN)
def test_a_landed_branch_is_torn_down_with_the_option_that_needs_no_pull_request(path: str) -> None:
    assert "done <name> --pushed" in _flat(PACKAGE / path)


@pytest.mark.feature("dev-takes-a-direct-push")
@pytest.mark.parametrize("kind", ["code", "ci"])
def test_a_worker_is_told_to_push_to_dev_and_close_its_task_from_the_commit(kind: str) -> None:
    text = prompt.build("sw", "/repo", "eng", "engineer@a1b2c3-0001", {"id": "t1", "title": "x", "kind": kind})
    steps = [line for line in text.splitlines() if line.startswith(("5. ", "6. "))]

    assert "no merge queue in agentihooks and agentihooks-bundle" in steps[0] and "origin HEAD:dev" in steps[0]
    assert "Any other repository keeps its own way in" in steps[0] and "GitHub rule" not in text
    assert "agentihooks swarm sw done --commit <full GitHub link of the commit on dev>" in steps[1]
    assert "a task marked as a fix also needs its registered fresh session check" in steps[1]
    assert MASTER_CLOSES.findall(text) == []


@pytest.mark.feature("dev-takes-a-direct-push")
@pytest.mark.parametrize("role", ["engineer", "cicd"])
def test_the_role_texts_close_a_landed_task_from_its_commit(role: str) -> None:
    folder = PACKAGE / "roles" / role
    files = [file for kind in ("*.md", "evals.json") for file in folder.rglob(kind)]
    skill = _flat(next(folder.rglob("SKILL.md")))

    assert {file.name: hits for file in files if (hits := MASTER_CLOSES.findall(_flat(file)))} == {}
    assert "swarm <slug> done --commit https://github.com/<owner>/<repo>/commit/<full-sha>" in skill
    assert "registered fresh session check" in skill


@pytest.mark.feature("dev-takes-a-direct-push")
def test_no_package_text_leaves_the_close_of_a_landed_task_to_the_master() -> None:
    found = {str(file.relative_to(ROOT)): hits for file in _texts() if (hits := MASTER_CLOSES.findall(_flat(file)))}

    assert found == {}


@pytest.mark.feature("dev-takes-a-direct-push")
def test_the_development_manifesto_closes_a_landed_task_from_its_commit() -> None:
    text = _flat(PACKAGE / "manifestos" / "DEVELOPMENT-MANIFESTO.md")

    assert "the worker closes landed work itself with `agentihooks swarm <slug> done --commit <commit-url>`" in text
    assert "A repository whose dev takes only pull requests closes on the merged pull request" in text
    assert "a task marked as a fix also needs its registered fresh session check after the release" in text


@pytest.mark.feature("dev-takes-a-direct-push")
def test_the_idle_nudge_names_the_commit_link_for_code() -> None:
    assert tick.NUDGE.format(slug="sw") == (
        "Swarm check: you are idle and your task is still open. If you are waiting on checks or a deploy, declare it "
        "with agentihooks swarm sw wait <minutes> --reason <what> and keep waiting. Otherwise finish it with agentihooks swarm sw done "
        "and the proof your task\'s kind needs (--pr <url> of its merged pull request), or agentihooks swarm sw block with the reason. "
        "Work landed on dev also gives --commit <full GitHub link of the commit on dev>, "
        "whose message names the task or its issue. "
        "Answer with those commands or agentihooks msg reply, never as text in this terminal."
    )


@pytest.mark.feature("dev-takes-a-direct-push")
def test_the_release_branch_stays_closed_to_agents() -> None:
    text = _flat(PACKAGE / "manifestos" / "CI-MANIFESTO.md")

    assert "Agents may open a PR into `main`, `master` or `v1` whenever needed; merging into them stays CI's" in text
