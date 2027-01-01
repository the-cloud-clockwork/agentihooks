from pathlib import Path

import pytest

from scripts.feature_checks import codex_renewal_kept
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.wall_clock


@pytest.mark.feature("codex-renewal-never-cut")
def test_a_slow_save_keeps_the_new_pair_after_the_start_returned(tmp_path: Path) -> None:
    assert codex_renewal_kept.slow_save_kept(tmp_path), "the key is spent and no pair is kept"


@pytest.mark.feature("codex-renewal-never-cut")
def test_a_hung_renewal_is_kept_within_its_limit_and_ended_by_the_sweep_after_it(tmp_path: Path) -> None:
    assert codex_renewal_kept.hung_ended(tmp_path)


@pytest.mark.feature("codex-renewal-never-cut")
def test_the_fresh_session_check_is_registered_and_passes() -> None:
    assert fresh_proof.CHECKS["codex-renewal-kept"] is codex_renewal_kept.read
    assert codex_renewal_kept.read()
