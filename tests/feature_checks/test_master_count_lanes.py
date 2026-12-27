from unittest.mock import patch

import pytest

from scripts.swarm import fresh_proof
from scripts.swarm_v2 import master_scale, masters

CHECK = "master-count-lanes"


@pytest.mark.feature("master-scale-spares-acting-front-door")
def test_the_registered_master_count_check_accepts_the_installed_shrink() -> None:
    assert fresh_proof.CHECKS[CHECK]()


@pytest.mark.feature("master-scale-spares-acting-front-door")
def test_the_master_count_check_refuses_retiring_the_only_live_master() -> None:
    with patch.object(masters, "lead_of", side_effect=lambda slug, live: masters.seats(slug, 1)[0]):
        assert not fresh_proof.CHECKS[CHECK]()


@pytest.mark.feature("master-scale-spares-acting-front-door")
def test_the_master_count_check_refuses_keeping_a_spare_beside_the_front_door() -> None:
    with patch.object(master_scale, "_ask", return_value=[]):
        assert not fresh_proof.CHECKS[CHECK]()
