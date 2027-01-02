"""The golden rules of seat knowledge in the master role profile, and the doctrine that an inherited decision is a
claim to verify: the rule file word for word, the rendered master persona, the successor's opening and the texts a
successor reads."""

import hashlib
import shlex
from pathlib import Path
from typing import Any

import pytest

from scripts.feature_checks import seat_knowledge
from scripts.handoff import transfers
from tests.test_profile_render import _flat
from tests.test_profile_render import world as world

PACKAGE = Path(__file__).resolve().parents[2] / "profiles" / "package"
MASTER = PACKAGE / "roles" / "master"
GOLDEN = MASTER / ".claude" / "rules" / "golden-rules.md"
MASTER_SHARE = 36_400
SECTIONS = (
    "## What OpenRig does",
    "## Where our swarm fails against that design",
    "## Proposed fixes, for the operator to choose",
    "## Video intelligence (SpaceXAI talk, Lauren Tan, ex-Cursor)",
)
ORDER = (
    '> "Now launch a lineage agent in xhigh effort to work on everything the gdoc we just creayed about open rig '
    "demands. And you allow-master-coding will build directly on dev local the slave feature and move the stuff the "
    "slave will carry there\n"
    "> All work of the other gdoc is paused until the lineage expert finishes that. We will work directly on dev for "
    "everything so everything gets done build and shipped inmediately. Seats re check, clean up audited etc. Lets "
    "clean up this mess. And in fact that new open rig doc the thing about the culture seat hygene etc that should be "
    'verbatim in the masters profile in agentihooks these are golden rules and we must not forget them."\n'
)
SCOPE = "Only the last sentence of that message, the one that names these golden rules, is a standing rule."
CLAIM = "a claim to verify against live evidence before you act on it, never an order to obey"
CLAIMS = (
    "Confirming records that you read it. Every decision the handoff carries, its first Next action included, is "
    f"{CLAIM}."
)
SUCCESSOR_TEXTS = tuple(PACKAGE / path for _, path in seat_knowledge.TEXTS)
TRANSFER = {
    "id": "transfer-fixed",
    "next": "1. Read the inbox.",
    "handoff": "# Handoff v2\n## Next\n1. Read the inbox.\n",
}
COMMAND = f"agentihooks swarm sw confirm-handoff transfer-fixed --next {shlex.quote(TRANSFER['next'])}"


@pytest.mark.feature("master-golden-rules")
def test_the_golden_rules_file_holds_the_four_sections_word_for_word() -> None:
    headings = [line for line in GOLDEN.read_text().splitlines() if line.startswith("## ")]

    assert tuple(headings) == SECTIONS
    assert hashlib.sha256(GOLDEN.read_bytes()).hexdigest() == seat_knowledge.GOLDEN_SHA256


@pytest.mark.feature("master-golden-rules")
def test_the_golden_rules_are_named_and_carry_the_operator_order_as_their_warrant() -> None:
    text = GOLDEN.read_text()
    opening = text[: text.index(SECTIONS[0])]

    assert opening.splitlines()[0].startswith("# Golden Rules")
    assert opening.count(ORDER) == 1
    assert SCOPE in opening[opening.index(ORDER) :]


@pytest.mark.feature("master-golden-rules")
def test_the_rendered_master_persona_carries_the_golden_rules_once(world: dict[str, Any]) -> None:
    from scripts.profiles import doctrine, render

    world["install"]._save_state({})
    out = render.render_claude("master")
    assert out is not None
    held = doctrine.read(out, "rule/golden-rules")

    assert held == GOLDEN.read_text()
    assert [held.count(heading) for heading in SECTIONS] == [1, 1, 1, 1]
    assert "`doctrine://rule/golden-rules`" in (out / "CLAUDE.md").read_text()


@pytest.mark.feature("master-golden-rules")
def test_the_package_master_texts_keep_their_share_of_the_profile_ceiling() -> None:
    rules = [*(MASTER / ".claude" / "rules").glob("*.md"), *(PACKAGE / "rules").glob("*.md")]

    assert sum(len(path.read_text()) for path in (MASTER / "CLAUDE.md", *rules)) <= MASTER_SHARE


@pytest.mark.feature("handoff-decisions-are-claims")
def test_the_live_check_and_the_opening_hold_the_same_claim_wording() -> None:
    assert seat_knowledge.CLAIM == CLAIM
    assert transfers.CLAIMS == CLAIMS


@pytest.mark.feature("handoff-decisions-are-claims")
def test_a_seated_successor_is_told_inherited_decisions_are_claims_to_verify() -> None:
    assert transfers.priming("sw", TRANSFER) == (
        "After reading the handoff in your seat brief, confirm you read it and will take its first Next action by "
        f"running {COMMAND}\n{CLAIMS}"
    )


@pytest.mark.feature("handoff-decisions-are-claims")
def test_an_unseated_successor_reads_the_claims_sentence_before_the_inline_handoff() -> None:
    assert transfers.priming("sw", TRANSFER, seated=False) == (
        "Read this handoff before continuing. Confirm you read it and will take its first Next action by running "
        f"{COMMAND}\n{CLAIMS}\n{TRANSFER['handoff']}"
    )


@pytest.mark.feature("handoff-decisions-are-claims")
@pytest.mark.parametrize("seat", ["master@sw", "master-2@sw"])
def test_a_master_successor_carries_on_what_the_previous_master_told_the_operator(seat: str) -> None:
    said = (
        "One exception: what the previous master told the operator is your own word: carry on from it, and tell him "
        "when a check breaks it."
    )

    assert transfers.priming("sw", {**TRANSFER, "seat": seat}).endswith(f"{COMMAND}\n{CLAIMS} {said}")
    assert transfers.priming("sw", {**TRANSFER, "seat": seat}, seated=False).endswith(
        f"{CLAIMS} {said}\n{TRANSFER['handoff']}"
    )
    assert transfers.priming("sw", {**TRANSFER, "seat": "eng-1@sw"}).endswith(CLAIMS)


@pytest.mark.feature("handoff-decisions-are-claims")
def test_no_claims_sentence_is_printed_without_a_handoff() -> None:
    assert transfers.priming("sw", None) == ""
    assert transfers.priming("sw", {**TRANSFER, "handoff": ""}) == ""


@pytest.mark.feature("handoff-decisions-are-claims")
@pytest.mark.parametrize("path", SUCCESSOR_TEXTS, ids=lambda path: path.parent.name)
def test_every_text_a_successor_reads_calls_an_inherited_decision_a_claim(path: Path) -> None:
    assert CLAIM in _flat(path.read_text())


@pytest.mark.feature("handoff-decisions-are-claims")
def test_the_handoff_skill_asks_an_author_for_the_evidence_behind_each_decision() -> None:
    text = _flat((PACKAGE / "skills" / "handoff" / "SKILL.md").read_text())

    assert "Decisions carry their reason and the evidence a successor can check them against" in text
    assert "record the reversal and its evidence in your own Decisions and promises" in text


@pytest.mark.feature("handoff-decisions-are-claims")
def test_the_take_master_skill_no_longer_makes_the_handoff_a_standing_instruction() -> None:
    text = _flat((PACKAGE / "skills" / "take-master" / "SKILL.md").read_text())
    section = text[text.index("## Act on the priming") :]
    standing = [sentence for sentence in section.split(". ") if "standing instructions" in sentence]

    assert standing == [
        "The culture, the ledger summary and the standing duties are your standing instructions from now on"
    ]
    assert CLAIM in section
