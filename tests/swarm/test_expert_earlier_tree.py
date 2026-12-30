"""The fresh session check of the expert landing sees an earlier expert's tree refused and a stranger's taken."""

from unittest.mock import patch

import pytest

from scripts.feature_checks import expert_earlier_tree
from scripts.feature_checks.registered import expert_landing_and_note
from scripts.swarm import expert_lineage

pytestmark = pytest.mark.unit


@pytest.mark.feature("one-landing-step")
@pytest.mark.parametrize("named", [(), (expert_earlier_tree.EARLIER, expert_earlier_tree.STRANGER)])
def test_the_expert_landing_check_fails_once_an_earlier_tree_is_refused_or_a_strangers_is_taken(
    named: tuple[str, ...],
) -> None:
    assert expert_landing_and_note.check()
    with patch.object(expert_lineage, "experts", return_value=named):
        assert not expert_landing_and_note.check()
