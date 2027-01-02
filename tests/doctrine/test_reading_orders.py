"""No compiled start of a package role loses a sentence that orders a reading, whatever text or renderer drops it."""

import json
from pathlib import Path

import pytest

from hooks.doctrine import layers, loader
from scripts.doctrine.compile import compile
from scripts.doctrine.reading_orders import lost, orders

PACKAGE = Path(__file__).resolve().parents[2] / "profiles" / "package"
ROLES = sorted(path.parent.name for path in PACKAGE.glob("roles/*/profile.yml"))
RECORD: dict[str, list[str]] = json.loads((Path(__file__).parent / "fixtures" / "reading_orders.json").read_text())


def _start(role: str, harness: str) -> str:
    folder = PACKAGE / "roles" / role
    found = [layers.Layer("package", PACKAGE), layers.Layer(f"package:{role}", folder)]
    compiled = compile(loader.load(found), [(role, folder / "CLAUDE.md")], harness)
    return f"{compiled.kernel}\n\n{compiled.role}"


def _recorded(role: str) -> list[str]:
    return RECORD["every role"] + RECORD.get(role, [])


@pytest.mark.feature("compiled-start-keeps-every-reading-order")
@pytest.mark.parametrize("harness", ["claude", "codex"])
@pytest.mark.parametrize("role", ROLES)
def test_a_compiled_start_keeps_every_recorded_reading_order(role: str, harness: str) -> None:
    start = _start(role, harness)
    recorded = _recorded(role)
    assert lost(start, recorded) == [], "a start lost a sentence that orders a reading"
    assert sorted(orders(start)) == sorted(recorded), "record a new one in tests/doctrine/fixtures/reading_orders.json"


@pytest.mark.feature("compiled-start-keeps-every-reading-order")
@pytest.mark.parametrize("role", ROLES)
def test_the_loss_of_any_one_reading_order_is_named(role: str) -> None:
    start = _start(role, "claude")
    recorded = _recorded(role)
    for sentence in recorded:
        assert lost(start.replace(sentence, ""), recorded) == [sentence]


@pytest.mark.feature("compiled-start-keeps-every-reading-order")
@pytest.mark.parametrize(
    "sentence",
    ["Read the rule first.", "Answer only after reading it.", "Read only the next one.", "An agent reads it."],
)
def test_every_way_to_speak_of_reading_counts_and_a_reworded_one_is_lost(sentence: str) -> None:
    assert orders(f"Pods are read-only. {sentence}\nAnswer then.") == [sentence]
    assert lost("Read the rule, if you like.", [sentence]) == [sentence]
