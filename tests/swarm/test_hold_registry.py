"""Every hold found in the source is registered with the number it moves, or sits on the list of holds that predate
the 48 hour rule, which may only shrink.

Holds are discovered, never listed by hand: the reasons the claim hold chain calls, and every swarm gate by name.
"""

import ast
from pathlib import Path

import pytest

from scripts.gates import catalog
from scripts.swarm import claim_hold, hold_expiry

FEATURE = "swarm-hold-registered-or-shrinking"
CHAIN = "hold"
PREDATES_RULE = frozenset(
    {
        "verification",
        "fresh_proof",
        "phased",
        "frozen",
        "waits",
        "thin",
        "settled",
        "change_class",
        "build",
        "claim-stop",
        "expert-stop",
        "first-read",
        "identity",
        "intent",
        "nightwatch",
        "one-push",
        "push-stop",
        "quiet",
        "recon",
        "reruns",
        "subagents",
        "trace-plan",
        "watch",
    }
)
LAST = "        or change_class.reason(task, doc)\n    )"
PLANTED = "        or change_class.reason(task, doc)\n        or planted(task)\n    )"


def claim_holds(source: str) -> set[str]:
    """The reasons the ``hold`` function of a claim hold source calls, each by its function or module name."""
    chain = next(node for node in ast.parse(source).body if isinstance(node, ast.FunctionDef) and node.name == CHAIN)
    return {ast.unparse(call.func).split(".")[0] for call in ast.walk(chain) if isinstance(call, ast.Call)}


def discovered(source: str) -> set[str]:
    """Every hold the source and the gate catalogue hold: the claim reasons and the gate names."""
    return claim_holds(source) | set(catalog.defaults())


def unregistered(found: set[str]) -> set[str]:
    """The holds that name no number in ``hold_expiry.HOLDS``."""
    return found - set(hold_expiry.HOLDS)


def claim_source() -> str:
    return Path(claim_hold.__file__).read_text()


def planted_source() -> str:
    """The claim hold source with one more reason chained that no hold registers."""
    return claim_source().replace(LAST, PLANTED, 1)


@pytest.mark.feature("swarm-hold-registered-or-shrinking")
def test_every_hold_is_registered_or_on_the_list_that_only_shrinks() -> None:
    assert unregistered(discovered(claim_source())) == PREDATES_RULE


@pytest.mark.feature("swarm-hold-registered-or-shrinking")
def test_the_claim_chain_is_read_from_the_source() -> None:
    assert claim_holds(claim_source()) == {
        "verification",
        "fresh_proof",
        "phased",
        "frozen",
        "waits",
        "thin",
        "settled",
        "change_class",
    }


@pytest.mark.feature("swarm-hold-registered-or-shrinking")
def test_a_planted_hold_with_no_number_turns_the_check_red() -> None:
    planted = planted_source()
    assert planted != claim_source()
    assert unregistered(discovered(planted)) - PREDATES_RULE == {"planted"}


@pytest.mark.feature("swarm-hold-registered-or-shrinking")
def test_a_planted_hold_registered_with_its_number_passes(monkeypatch: pytest.MonkeyPatch) -> None:
    planted = planted_source()
    spec = hold_expiry.HoldSpec("planted", "merged", hold_expiry.UP)
    monkeypatch.setattr(hold_expiry, "HOLDS", {**hold_expiry.HOLDS, "planted": spec})
    assert unregistered(discovered(planted)) == PREDATES_RULE


@pytest.mark.feature("swarm-hold-registered-or-shrinking")
def test_registering_a_listed_hold_turns_the_check_red_until_the_list_shrinks(monkeypatch: pytest.MonkeyPatch) -> None:
    spec = hold_expiry.HoldSpec("thin", "median_hours_open", hold_expiry.DOWN)
    monkeypatch.setattr(hold_expiry, "HOLDS", {**hold_expiry.HOLDS, "thin": spec})
    assert unregistered(discovered(claim_source())) == PREDATES_RULE - {"thin"}
