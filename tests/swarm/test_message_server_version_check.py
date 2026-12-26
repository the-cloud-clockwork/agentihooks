"""The live check of the message server version answers no once the stack an install writes starts another version."""

from pathlib import Path

import pytest

from scripts.feature_checks import message_server_version
from scripts.swarm import fresh_proof, stack_init

pytestmark = pytest.mark.unit

OVERLAY = "services:\n  nats:\n    image: mirror.gcr.io/library/nats:2.15-alpine\n"


@pytest.mark.feature("message-server-one-version")
def test_the_registered_check_sees_the_stack_start_the_pinned_message_server() -> None:
    assert fresh_proof.CHECKS["message-server-version"] is message_server_version.started
    assert message_server_version.started()


@pytest.mark.feature("message-server-one-version")
@pytest.mark.parametrize("name", ["compose.yaml", stack_init.HOST])
def test_the_registered_check_fails_once_the_stack_starts_another_message_server(
    name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stack_init.materialize(tmp_path)
    (tmp_path / name).write_text(OVERLAY)
    monkeypatch.setattr(stack_init, "BUNDLED", tmp_path)
    assert not message_server_version.started()
