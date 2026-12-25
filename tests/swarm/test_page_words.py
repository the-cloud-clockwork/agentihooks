"""The fresh session check of the ledger page answers no once a control says its state a second time in words."""

import shutil
from pathlib import Path
from unittest.mock import patch

import pytest

from scripts.feature_checks import page_words
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit

DOCTOR = 'on && doctor.state !== "running" ? doctor.state : ""'
PHASE = 'h("span", { class: "phase-state", text: phaseStatus(item).label })),'


@pytest.mark.feature("ledger-control-says-state-once")
@pytest.mark.parametrize(
    ("script", "shown", "repeated"),
    [
        ("swarm.js", DOCTOR, 'on ? doctor.state : ""'),
        ("swarm.js", DOCTOR, f'{DOCTOR} || "not running"'),
        ("render.js", "phaseState(item)),", PHASE),
        ("hives.js", "(hive.unread || hive.cap !== hive.max_agents) && `capped", "`capped"),
        ("context.js", "card.receipt || undefined", "card.receipt || card.receipt_state"),
    ],
)
def test_the_page_check_fails_once_a_control_repeats_its_state(
    tmp_path: Path, script: str, shown: str, repeated: str
) -> None:
    assert fresh_proof.CHECKS["ledger-page-state-once"] is page_words.said_once
    assert page_words.said_once() is True
    page = tmp_path / "js"
    shutil.copytree(page_words.PAGE, page)
    text = (page / script).read_text(encoding="utf-8")
    assert text.count(shown) == 1
    (page / script).write_text(text.replace(shown, repeated), encoding="utf-8")
    with patch.object(page_words, "PAGE", page):
        assert page_words.said_once() is False
