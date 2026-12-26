import json
import subprocess
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from scripts.ci_lab import plant_grade, plant_proofs
from scripts.feature_checks import plant_test_pair
from scripts.feature_checks.plant_test_pair import (
    BROKEN,
    GREEN,
    HEALTHY,
    MODULE,
    NAME,
    NAMED,
    PASSED,
    PLANT,
    RED,
    RETRY_PLANT,
    graded,
)
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit
CATALOG = Path(__file__).resolve().parent / "plants"


def git(root: Path, *arguments: str) -> str:
    command = ["git", "-C", str(root), *arguments]
    return subprocess.run(command, check=True, capture_output=True, text=True).stdout


def seeded(root: Path, plant: dict[str, Any]) -> Path:
    catalog = root / plant_proofs.CATALOG
    catalog.mkdir(parents=True)
    (catalog / f"{NAME}.json").write_text(json.dumps(plant))
    git(root, "init", "-q")
    git(root, "config", "user.name", "Pair")
    git(root, "config", "user.email", "pair@example.invalid")
    git(root, "add", ".")
    git(root, "commit", "-qm", "Seed")
    return root


@pytest.mark.feature("lab-plant-test-pair")
def test_a_twin_with_edits_is_the_green_commit_and_the_plant_stands_on_it(tmp_path: Path) -> None:
    root = seeded(tmp_path, PLANT)
    pair = plant_proofs.prepare(root, NAME, "HEAD")
    assert pair.also == ("test-count",)
    assert git(root, "rev-parse", f"{pair.green}^", f"{pair.red}^").split() == [pair.base, pair.green]
    assert git(root, "diff", "--name-status", pair.base, pair.green) == f"A\t{MODULE}\n"
    assert git(root, "diff", "--name-status", pair.green, pair.red) == f"M\t{MODULE}\n"
    assert git(root, "ls-tree", pair.red, "--", MODULE).startswith("100644 blob ")
    assert git(root, "show", f"{pair.green}:{MODULE}") == HEALTHY
    assert git(root, "show", f"{pair.red}:{MODULE}") == BROKEN


@pytest.mark.feature("lab-plant-test-pair")
def test_a_plant_without_a_twin_keeps_an_unchanged_twin_and_names_one_gate(tmp_path: Path) -> None:
    root = seeded(tmp_path, {"gate": "unit/stand-in", "reason": "broke", "edits": PLANT["twin"]})
    pair = plant_proofs.prepare(root, NAME, "HEAD")
    assert pair.also == ()
    assert git(root, "diff", "--name-status", pair.base, pair.green) == ""
    assert git(root, "diff", "--name-status", pair.green, pair.red) == f"A\t{MODULE}\n"


@pytest.mark.feature("lab-plant-test-pair")
def test_a_twin_and_its_plant_add_at_most_one_module_together(tmp_path: Path) -> None:
    other = {"path": "tests/ci_lab/test_other.py", "before": "", "after": HEALTHY}
    root = seeded(tmp_path, {**PLANT, "edits": [other]})
    with pytest.raises(ValueError, match="has an edit with an empty old text"):
        plant_proofs.prepare(root, NAME, "HEAD")


@pytest.mark.feature("lab-plant-test-pair")
def test_a_pair_is_proven_when_its_twin_ran_and_its_plant_fails_on_every_named_gate(tmp_path: Path) -> None:
    assert graded(seeded(tmp_path, PLANT), GREEN, RED)


@pytest.mark.feature("lab-plant-test-pair")
@pytest.mark.parametrize(
    ("green", "red"),
    [
        ({"test-count": "success"}, RED),
        ({"unit": "success"}, RED),
        ({**GREEN, "unit": "skipped"}, RED),
        ({**GREEN, "test-count": "neutral"}, RED),
        ({**GREEN, "test-count": "failure"}, RED),
        (GREEN, {**RED, "test-count": "success"}),
        (GREEN, {**RED, "unit": "success"}),
        (GREEN, {"unit": "failure"}),
        (GREEN, {**RED, "lint": "failure"}),
    ],
    ids=[
        "twin without the unit verdict",
        "twin without the further verdict",
        "twin with a skipped unit",
        "twin with a neutral further gate",
        "twin red on the further gate",
        "plant green on the further gate",
        "plant green on its own gate",
        "plant without the further verdict",
        "plant red on a gate it does not name",
    ],
)
def test_a_pair_is_refused_on_a_missing_verdict_or_a_gate_it_does_not_name(
    tmp_path: Path, green: dict[str, str], red: dict[str, str]
) -> None:
    root = seeded(tmp_path, PLANT)
    assert graded(root, GREEN, RED)
    assert not graded(root, green, red)


@pytest.mark.feature("lab-plant-test-pair")
def test_the_broken_batch_twin_adds_one_healthy_module_and_names_the_test_count() -> None:
    plant = json.loads((CATALOG / "unit.broken-batch.json").read_text())
    [added], [edit] = plant["twin"], plant["edits"]
    assert plant["also"] == ["test-count"]
    assert (added["path"], added["before"]) == (edit["path"], "")
    assert added["after"] == edit["before"]
    assert "def test_a_planted_test_passes() -> None:" in added["after"]


@pytest.mark.feature("lab-plant-test-pair")
def test_the_fresh_session_check_fails_once_a_wrong_pair_passes_or_a_right_one_is_refused() -> None:
    assert fresh_proof.CHECKS["lab-plant-test-pair"] is plant_test_pair.proven
    assert plant_test_pair.proven()
    with patch.object(plant_grade, "_verdict", return_value="link"):
        assert not plant_test_pair.proven()
    with patch.object(plant_grade, "_verdict", side_effect=ValueError):
        assert not plant_test_pair.proven()


@pytest.mark.feature("lab-plant-retry-pair")
def test_a_retry_pair_is_proven_when_both_grades_pass_and_only_the_plants_names_a_retry(tmp_path: Path) -> None:
    root = seeded(tmp_path, RETRY_PLANT)
    assert plant_proofs.prepare(root, NAME, "HEAD").retry
    assert graded(root, PASSED, PASSED, NAMED)


@pytest.mark.feature("lab-plant-retry-pair")
@pytest.mark.parametrize(
    ("green", "red", "retried"),
    [
        (PASSED, PASSED, (False, False)),
        (PASSED, PASSED, (True, True)),
        (PASSED, PASSED, (True, False)),
        (PASSED, {"unit": "failure"}, NAMED),
        (PASSED, {**PASSED, "lint": "failure"}, NAMED),
        (PASSED, {}, NAMED),
        ({"unit": "failure"}, PASSED, NAMED),
        ({}, PASSED, NAMED),
    ],
    ids=[
        "plant without a named retry",
        "twin with a named retry",
        "retry named on the twin alone",
        "plant red on its gate",
        "plant red on another gate",
        "plant without a verdict",
        "red twin",
        "twin without a verdict",
    ],
)
def test_a_retry_pair_is_refused_on_any_other_answer(
    tmp_path: Path, green: dict[str, str], red: dict[str, str], retried: tuple[bool, bool]
) -> None:
    root = seeded(tmp_path, RETRY_PLANT)
    assert graded(root, PASSED, PASSED, NAMED)
    assert not graded(root, green, red, retried)


@pytest.mark.feature("lab-plant-retry-pair")
def test_a_plant_without_the_retry_key_still_has_to_turn_its_gates_red(tmp_path: Path) -> None:
    root = seeded(tmp_path, PLANT)
    assert not plant_proofs.prepare(root, NAME, "HEAD").retry
    assert not graded(root, GREEN, GREEN, NAMED)


@pytest.mark.feature("lab-plant-retry-pair")
def test_the_fail_once_plant_is_the_one_retry_plant_and_its_twin_runs_the_same_test_without_the_fault() -> None:
    plants = {path.stem: json.loads(path.read_text()) for path in CATALOG.glob("*.json")}
    assert [name for name, plant in plants.items() if "retry" in plant] == ["unit.fail-once"]
    plant = plants["unit.fail-once"]
    [added], [edit] = plant["twin"], plant["edits"]
    assert plant["retry"] is True
    assert (added["path"], added["before"], added["after"]) == (edit["path"], "", edit["before"])
    test = "def test_a_planted_test_fails_its_first_lab_attempt_and_passes_the_retry("
    assert test in added["after"] and test in edit["after"]
    assert "fail_once" not in added["after"]


@pytest.mark.feature("lab-plant-retry-pair")
def test_the_fresh_session_check_of_a_retry_pair_fails_once_the_verdict_is_wrong() -> None:
    assert fresh_proof.CHECKS["lab-plant-retry-pair"] is plant_test_pair.retry_proven
    assert plant_test_pair.retry_proven()
    with patch.object(plant_grade, "_verdict", return_value="link"):
        assert not plant_test_pair.retry_proven()
    with patch.object(plant_grade, "_verdict", side_effect=ValueError):
        assert not plant_test_pair.retry_proven()
