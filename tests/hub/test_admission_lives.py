"""Hub admission counts every claim life and refuses none for its count: the claim cap is gone."""

from typing import Any

import pytest

from scripts.gates.log import gate_log_path
from scripts.hub import claims
from tests.helpers import store_seed
from tests.hub.test_admission import SLUG, ask
from tests.hub.test_admission import rig as rig
from tests.hub.test_claim_lives import started


@pytest.mark.feature("log-only-gates-removed")
def test_a_fourth_life_is_admitted_counted_and_logs_no_gate_row(rig: Any) -> None:
    for _ in range(3):
        store_seed.count_claim(rig.store, SLUG, "t1")
    admitted = rig.admitter.admit(SLUG, ask())
    assert admitted is not None
    claims.Claims(rig.store).handle(started(admitted))
    assert (rig.rows["t1"]["state"], rig.store.claims(SLUG, "t1")) == ("claimed", 4)
    assert not gate_log_path(SLUG).exists()
