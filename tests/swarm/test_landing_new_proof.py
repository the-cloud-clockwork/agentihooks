"""A landing asks for a new type proof when the Python its rebase brought in touches the landed Python."""

from pathlib import Path
from typing import Any

import pytest

from scripts.feature_checks import landing_new_proof
from scripts.swarm import fresh_proof, landing, merge_queue, run_wait
from scripts.swarm.store import SwarmError
from tests.swarm.test_landing import Bench, bench, commit, git

__all__ = ["bench"]

pytestmark = pytest.mark.unit

RUN = "https://github.com/team/repo/actions/runs/7"
HELPER = "def gone() -> None: ...\n" + "\n" * 8 + "def kept() -> None: ...\n"
REMOVED = HELPER.replace("gone", "other")
CALLER = "from helper import gone\n\ngone()\n"
PACKAGE = "class Declared:\n    kept: bool\n\n\ndef step() -> Declared: ...\n"
CHANGED = PACKAGE.replace("    kept: bool\n", "    kept: bool\n    late: bool\n")
Proofs = dict[str, str | None]


def _tree(root: Path) -> str:
    return git(root, "rev-parse", "HEAD^{tree}")


def _github(monkeypatch: pytest.MonkeyPatch, proofs: Proofs | None) -> None:
    """Have GitHub hold these type proofs, a tree and its conclusion each, or no proofs workflow without any dict."""

    def graphql(query: str, variables: dict[str, str], timeout: float) -> dict[str, Any]:
        runs = [
            {
                "url": RUN,
                "checkSuite": {
                    "branch": {"name": "proof"},
                    "commit": {"tree": {"oid": tree}},
                    "checkRuns": {
                        "nodes": [{"status": "COMPLETED" if ended else "IN_PROGRESS", "conclusion": ended}],
                    },
                },
            }
            for tree, ended in (proofs or {}).items()
        ]
        for run in runs:
            run["checkSuite"]["landingChecks"] = run["checkSuite"]["checkRuns"]
        return {"resource": None if proofs is None else {"runs": {"nodes": runs}}}

    monkeypatch.setattr(landing.publish_queue, "github", lambda remote: ("team", "repo"))
    monkeypatch.setattr(merge_queue, "graphql", graphql)
    monkeypatch.setattr(run_wait, "static_findings", lambda target, caller: ("", []))


def _written(bench: Bench, monkeypatch: pytest.MonkeyPatch, name: str = "caller.py", text: str = CALLER) -> Proofs:
    """Commit one file over a dev that holds the helper, and return the proofs GitHub holds: a green one of it."""
    bench.move("helper.py", HELPER)
    git(bench.root, "fetch", "-q", "origin", "dev")
    git(bench.root, "rebase", "-q", "origin/dev")
    commit(bench.root, name, text)
    proofs: Proofs = {_tree(bench.root): "SUCCESS"}
    _github(monkeypatch, proofs)
    return proofs


def _refusal(bench: Bench) -> str:
    dev = bench.dev()
    with pytest.raises(SwarmError) as refused:
        bench.land()
    assert bench.dev() == dev
    return str(refused.value)


@pytest.mark.feature("landing-asks-new-type-proof")
def test_a_landing_that_calls_a_function_dev_removed_is_refused_with_the_command_of_a_new_proof(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    _written(bench, monkeypatch)
    bench.move("helper.py", REMOVED)

    refused = _refusal(bench)

    ref = f"engineer-test-{git(bench.root, 'rev-parse', '--short=12', 'HEAD')}"
    assert "helper.py touches caller.py" in refused
    assert f"git push origin HEAD:refs/heads/{ref}\n" in refused
    assert f"gh workflow run proofs.yml --ref {ref} -f proof={landing.type_proof.landing_kind()}" in refused
    assert _refusal(bench) == refused


@pytest.mark.feature("landing-asks-new-type-proof")
def test_one_green_proof_of_the_rebased_head_lands_while_dev_gains_nothing_that_touches_it(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    proofs = _written(bench, monkeypatch)
    bench.move("helper.py", REMOVED)
    _refusal(bench)
    proofs[_tree(bench.root)] = "SUCCESS"
    bench.move("alone.py", "ALONE = 1\n")

    assert bench.land()["head"] == bench.dev()


@pytest.mark.feature("landing-asks-new-type-proof")
def test_a_proven_head_is_refused_again_once_dev_gains_more_that_touches_it(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    proofs = _written(bench, monkeypatch)
    bench.move("helper.py", REMOVED)
    _refusal(bench)
    proofs[_tree(bench.root)] = "SUCCESS"
    bench.move("helper.py", REMOVED.replace("kept", "renamed"))

    assert "helper.py touches caller.py" in _refusal(bench)


@pytest.mark.feature("landing-asks-new-type-proof")
@pytest.mark.parametrize(("ended", "said"), [(None, "wait for"), ("FAILURE", "repair")])
def test_no_second_proof_is_asked_for_a_tree_whose_proof_still_runs_or_failed(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, ended: str | None, said: str
) -> None:
    proofs = _written(bench, monkeypatch)
    bench.move("helper.py", REMOVED)
    _refusal(bench)
    proofs[_tree(bench.root)] = ended

    refused = _refusal(bench)

    assert said in refused and RUN in refused
    assert "gh workflow run" not in refused


@pytest.mark.feature("landing-asks-new-type-proof")
@pytest.mark.parametrize(
    ("mine", "gained", "said"),
    [
        (("caller.py", CALLER), ("reader.py", "import caller\n"), "reader.py touches caller.py"),
        (("helper.py", HELPER + "\nLAST = 1\n"), ("helper.py", REMOVED), "helper.py touches helper.py"),
    ],
    ids=["a-file-that-imports-it", "the-same-file"],
)
def test_the_refusal_names_the_file_that_came_in_and_what_it_touches(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, mine: tuple[str, str], gained: tuple[str, str], said: str
) -> None:
    _written(bench, monkeypatch, *mine)
    bench.move(*gained)

    assert said in _refusal(bench)


@pytest.mark.feature("landing-asks-new-type-proof")
def test_a_landing_that_imports_a_module_dev_deleted_is_refused(bench: Bench, monkeypatch: pytest.MonkeyPatch) -> None:
    _written(bench, monkeypatch)
    git(bench.other, "rm", "-q", "helper.py")
    git(bench.other, "commit", "-qm", "delete the helper")
    git(bench.other, "push", "-q", "origin", "HEAD:dev")

    assert "helper.py touches caller.py" in _refusal(bench)


@pytest.mark.feature("landing-asks-new-type-proof")
def test_a_cut_list_of_files_says_how_many_more_there_are(bench: Bench, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(landing, "REASON_LINES", 1)
    _written(bench, monkeypatch)
    bench.move("helper.py", REMOVED)
    bench.move("reader.py", "import caller\n")

    assert "helper.py touches caller.py\nand 1 more\n" in _refusal(bench)


@pytest.mark.feature("landing-asks-new-type-proof")
@pytest.mark.parametrize(
    ("mine", "gained"),
    [
        (("caller.py", CALLER), ("notes.md", "words\n")),
        (("caller.py", CALLER), ("alone.py", "ALONE = 1\n")),
        (("notes.md", "words\n"), ("helper.py", REMOVED)),
    ],
    ids=["only-text-came-in", "unrelated-python-came-in", "no-python-is-landed"],
)
def test_a_landing_whose_code_nothing_touched_lands_at_once(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, mine: tuple[str, str], gained: tuple[str, str]
) -> None:
    _written(bench, monkeypatch, *mine).clear()
    bench.move(*gained)

    assert bench.land()["head"] == bench.dev()


def _package(bench: Bench, initializer: str = PACKAGE) -> None:
    """Have dev hold a package with one module of its own."""
    for root in (bench.root, bench.other):
        (root / "steps").mkdir()
    bench.move("steps/__init__.py", initializer)
    bench.move("steps/agents.py", "REAP = 1\n")


@pytest.mark.feature("landing-asks-new-type-proof")
@pytest.mark.parametrize(
    "reader",
    ["from steps import agents\n", "from steps.agents import REAP\n", "import steps.agents as agents\n"],
    ids=["from-the-package", "from-the-module", "under-another-name"],
)
@pytest.mark.parametrize("initializer_lands", [True, False], ids=["it-lands", "dev-gained-it"])
def test_a_file_that_only_passes_through_a_changed_package_initializer_asks_for_no_proof(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, reader: str, initializer_lands: bool
) -> None:
    _package(bench)
    changed, passing = ("steps/__init__.py", CHANGED), ("reader.py", reader)
    mine, gained = (changed, passing) if initializer_lands else (passing, changed)
    _written(bench, monkeypatch, *mine)
    bench.move(*gained)

    assert bench.land()["head"] == bench.dev()


@pytest.mark.feature("landing-asks-new-type-proof")
@pytest.mark.parametrize(
    "reader",
    [
        "from steps import Declared\n",
        "from steps import agents, step\n",
        "from steps import agents\nfrom steps import step\n",
        "from steps import *\n",
        "import steps\n",
        "import steps as other\n",
        "import steps.agents\n\nsteps.step()\n",
    ],
    ids=["a-name", "a-name-beside-a-module", "in-two-lines", "every-name", "whole", "renamed", "dotted"],
)
@pytest.mark.parametrize("initializer_lands", [True, False], ids=["it-lands", "dev-gained-it"])
def test_a_file_that_can_take_a_name_of_a_changed_package_initializer_still_asks_for_a_proof(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, reader: str, initializer_lands: bool
) -> None:
    _package(bench)
    changed, taking = ("steps/__init__.py", CHANGED), ("reader.py", reader)
    mine, gained = (changed, taking) if initializer_lands else (taking, changed)
    _written(bench, monkeypatch, *mine)
    bench.move(*gained)

    assert f"{gained[0]} touches {mine[0]}" in _refusal(bench)


@pytest.mark.feature("landing-asks-new-type-proof")
@pytest.mark.parametrize(
    ("before", "after"),
    [(PACKAGE, f"{PACKAGE}\nagents = 1\n"), (f"{PACKAGE}\nagents = 1\n", PACKAGE)],
    ids=["binds-it-now", "bound-it-before"],
)
def test_a_module_whose_name_the_changed_initializer_binds_itself_still_asks_for_a_proof(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, before: str, after: str
) -> None:
    _package(bench, before)
    _written(bench, monkeypatch, "caller.py", "from steps import agents\n")
    bench.move("steps/__init__.py", after)

    assert "steps/__init__.py touches caller.py" in _refusal(bench)


@pytest.mark.feature("landing-asks-new-type-proof")
def test_a_file_that_passes_through_a_package_still_asks_once_the_module_it_reads_changed(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    _package(bench)
    _written(bench, monkeypatch, "caller.py", "from steps import agents\n")
    bench.move("steps/agents.py", "KEPT = 1\n")

    assert "steps/agents.py touches caller.py" in _refusal(bench)


@pytest.mark.feature("fresh-checks-own-files")
def test_two_landings_that_each_add_a_fresh_session_check_need_no_second_proof(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = Path("scripts/feature_checks/registered")
    for name in ("scripts/swarm/fresh_proof.py", "scripts/feature_checks/register.py", f"{folder}/__init__.py"):
        for root in (bench.root, bench.other):
            (root / name).parent.mkdir(parents=True, exist_ok=True)
        bench.move(name, (fresh_proof.SOURCE / name).read_text())
    registration = "from scripts.feature_checks import {0}\n\ncheck = {0}.holds\n"
    _written(bench, monkeypatch, f"{folder}/mine.py", registration.format("mine")).clear()
    bench.move(f"{folder}/theirs.py", registration.format("theirs"))

    assert bench.land()["head"] == bench.dev()


@pytest.mark.feature("landing-asks-new-type-proof")
@pytest.mark.parametrize("answers", [True, False], ids=["no-proofs-workflow", "no-answer"])
def test_a_landing_github_cannot_be_asked_about_lands(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, answers: bool
) -> None:
    _written(bench, monkeypatch)
    _github(monkeypatch, None)

    def silent(*_: object, **__: object) -> dict[str, Any]:
        raise SwarmError("GitHub API: timed out")

    if not answers:
        monkeypatch.setattr(merge_queue, "graphql", silent)
    bench.move("helper.py", REMOVED)

    assert bench.land()["head"] == bench.dev()


@pytest.mark.feature("landing-asks-new-type-proof")
def test_a_dev_that_moves_during_the_landing_is_judged_on_the_next_attempt(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    _written(bench, monkeypatch)

    def guard(root: Path, slug: str) -> None:
        bench.move("helper.py", REMOVED)

    with pytest.raises(SwarmError, match="helper.py touches caller.py"):
        bench.land(guard)

    assert "write caller.py" not in git(bench.remote, "log", "--format=%s", "dev")


@pytest.mark.feature("landing-asks-new-type-proof")
def test_a_rebase_finished_by_hand_after_a_conflict_is_judged_too(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    _written(bench, monkeypatch)
    commit(bench.root, "shared.txt", "mine\n")
    bench.move("helper.py", REMOVED)
    bench.move("shared.txt")
    assert "conflicts in shared.txt" in _refusal(bench)
    git(bench.root, "rebase", "-q", "-X", "theirs", "origin/dev")

    assert "helper.py touches caller.py" in _refusal(bench)


@pytest.mark.feature("landing-asks-new-type-proof")
def test_a_landed_worktree_starts_its_next_landing_anew(bench: Bench, monkeypatch: pytest.MonkeyPatch) -> None:
    proofs = _written(bench, monkeypatch)
    bench.move("helper.py", REMOVED)
    _refusal(bench)
    proofs[_tree(bench.root)] = "SUCCESS"
    bench.land()
    proofs.clear()
    commit(bench.root, "caller.py", CALLER.replace("gone", "other"))

    assert bench.land()["head"] == bench.dev()


@pytest.mark.feature("landing-asks-new-type-proof")
def test_the_registered_check_sees_the_refusal_and_the_landings_that_go() -> None:
    assert fresh_proof.CHECKS["landing-asks-new-type-proof"] is landing_new_proof.asks
    assert landing_new_proof.asks()


@pytest.mark.feature("landing-asks-new-type-proof")
def test_the_registered_check_fails_on_a_landing_that_never_refuses_or_always_does(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def always(*_: object) -> None:
        raise SwarmError("helper.py touches caller.py: gh workflow run proofs.yml")

    for broken in (lambda *_: None, always):
        monkeypatch.setattr(landing, "_ungraded", broken)
        assert not landing_new_proof.asks()
