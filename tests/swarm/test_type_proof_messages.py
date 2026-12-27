from unittest.mock import patch

import pytest

from scripts import type_gate
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("type-proof-prints-messages")
def test_the_messages_check_fails_once_the_gate_keeps_no_error_of_a_refused_file() -> None:
    compared = type_gate.compared
    check = fresh_proof.CHECKS["type-proof-prints-messages"]
    assert check()
    with patch.object(type_gate, "compared", lambda head, files, allowed, _found: compared(head, files, allowed)):
        assert not check()
