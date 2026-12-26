"""The fresh session check that the loaded master role and skills state the slot rule."""

import shutil
from pathlib import Path

import pytest
import yaml

from scripts.feature_checks import slot_rule_words
from scripts.swarm import fresh_proof
from tests.test_slot_rule_docs import RULE


@pytest.fixture
def package(tmp_path: Path) -> Path:
    for name in slot_rule_words.TEXTS:
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(slot_rule_words.PACKAGE / name, tmp_path / name)
    return tmp_path


@pytest.mark.feature("slot-rule-words")
def test_the_registered_check_passes_on_the_shipped_texts() -> None:
    assert fresh_proof.CHECKS["slot-rule-words"]() is True


@pytest.mark.feature("slot-rule-words")
@pytest.mark.parametrize("name", slot_rule_words.TEXTS)
@pytest.mark.parametrize("fact", ["Every Claude master", "70% of the week left", "98% of its week"])
def test_the_check_fails_once_a_text_leaves_out_a_part_of_the_rule(package: Path, name: str, fact: str) -> None:
    assert slot_rule_words.stated(package) is True
    text = " ".join((package / name).read_text().split())
    (package / name).write_text(text.replace(fact, ""))
    assert slot_rule_words.stated(package) is False


@pytest.mark.feature("slot-rule-words")
@pytest.mark.parametrize("name", slot_rule_words.TEXTS)
def test_the_check_fails_once_an_old_wording_is_back(package: Path, name: str) -> None:
    with (package / name).open("a") as text:
        text.write("\nOnly a Claude front door takes the\nclaude ai login.\n")
    assert slot_rule_words.stated(package) is False


@pytest.mark.feature("slot-rule-words")
def test_the_check_fails_without_the_texts(tmp_path: Path) -> None:
    assert slot_rule_words.stated(tmp_path) is False


@pytest.mark.feature("slot-rule-words")
def test_the_check_refuses_the_same_wordings_as_the_rule() -> None:
    rule = yaml.safe_load(RULE.read_text())["rules"][0]
    assert [each["pattern-regex"] for each in rule["pattern-either"]] == list(slot_rule_words.RETIRED)
