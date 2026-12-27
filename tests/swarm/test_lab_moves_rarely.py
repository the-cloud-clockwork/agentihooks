"""The live check of the lab's pace answers no once the publisher breaks its promise."""

from datetime import timedelta
from unittest.mock import patch

import pytest

from scripts import swarm_dev_images as images
from scripts.feature_checks import lab_moves_rarely
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("lab-image-tag-thirty-minutes")
def test_the_lab_pace_check_fails_once_the_lab_moves_too_early_or_a_repair_waits() -> None:
    assert fresh_proof.CHECKS["lab-moves-rarely"] is lab_moves_rarely.moves_rarely
    assert lab_moves_rarely.moves_rarely()
    for name, wrong in (("LAB_WINDOW", timedelta(minutes=35)), ("_repairs", lambda history, last: set())):
        with patch.object(images, name, wrong):
            assert not lab_moves_rarely.moves_rarely()
