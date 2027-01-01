import pytest

from scripts.hive import headroom
from scripts.inbox import addresses
from scripts.swarm import fresh_proof

CHECK = "hive-answers-unnamed-session"


@pytest.mark.feature("hive-answers-unnamed-session")
def test_the_registered_check_accepts_the_published_id_and_name_and_refuses_an_unknown_one() -> None:
    assert fresh_proof.CHECKS[CHECK]()


@pytest.mark.feature("hive-answers-unnamed-session")
def test_the_check_fails_when_the_machine_publishes_no_addresses(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(headroom, "_addresses", lambda *_: {})
    assert not fresh_proof.CHECKS[CHECK]()


@pytest.mark.feature("hive-answers-unnamed-session")
def test_the_check_fails_when_any_address_is_accepted(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(addresses, "remote_session", lambda *_: True)
    assert not fresh_proof.CHECKS[CHECK]()
