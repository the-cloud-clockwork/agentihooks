from unittest.mock import Mock

import pytest

from scripts.feature_checks import plain_linux_runtime
from scripts.feature_checks.registered.plain_linux_runtime import check


@pytest.mark.feature("plain-linux-runtime")
def test_fresh_agent_path_proof_starts_a_child() -> None:
    assert check is plain_linux_runtime.holds
    assert check()


@pytest.mark.feature("plain-linux-runtime")
def test_fresh_agent_path_proof_rejects_unsanitized_launch_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(plain_linux_runtime.init_agent, "_launch_environ", lambda env, *_: env)
    assert not check()


@pytest.mark.feature("plain-linux-runtime")
def test_fresh_agent_path_proof_requires_the_child_receipt(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(plain_linux_runtime.subprocess, "run", Mock(return_value=Mock(returncode=0)))
    assert not check()
