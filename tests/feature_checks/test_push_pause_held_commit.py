import pytest

from hooks.context import prepush_guard
from scripts.feature_checks import push_pause_held_commit
from scripts.swarm import fresh_proof


@pytest.mark.feature("push-pause-passes-held-commit")
def test_the_registered_pause_check_passes() -> None:
    assert fresh_proof.CHECKS["push-pause-held-commit"] is push_pause_held_commit.passes_held_commit
    assert push_pause_held_commit.passes_held_commit()


@pytest.mark.feature("push-pause-passes-held-commit")
@pytest.mark.parametrize("held", [False, True])
def test_the_pause_check_fails_once_every_push_waits_or_none_does(monkeypatch: pytest.MonkeyPatch, held: bool) -> None:
    monkeypatch.setattr(prepush_guard, "_held", lambda *_: held)
    assert not push_pause_held_commit.passes_held_commit()
