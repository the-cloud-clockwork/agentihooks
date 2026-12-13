from pathlib import Path

import pytest

from scripts.instruction_register import operator_rules

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.feature("operator-rules-docs-culture")
def test_the_committed_page_is_exactly_what_the_generator_writes() -> None:
    text = (ROOT / operator_rules.PAGE).read_text()
    rules = operator_rules.parse(text)
    assert len(rules) > 0
    assert len({rule.id for rule in rules}) == len(rules)
    assert operator_rules.page(rules) == text


@pytest.mark.feature("operator-rules-docs-culture")
def test_a_hand_edited_rule_block_no_longer_round_trips() -> None:
    text = (ROOT / operator_rules.PAGE).read_text()
    edited = text + "- a hand written rule\n"
    assert operator_rules.page(operator_rules.parse(edited)) != edited
