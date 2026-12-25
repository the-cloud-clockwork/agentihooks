"""What a connector must offer, and how one is found and checked."""

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from hooks.connectors import contract, discovery, host
from hooks.connectors.attempt import attempt
from hooks.connectors.contract import Block, ConnectorError
from hooks.connectors.host import Caller
from tests.connectors.conftest import Homes, Install
from tests.connectors.fakes import Fake

pytestmark = pytest.mark.unit


class _Without(Fake):
    refresh = None  # type: ignore[assignment]


class _TwoArguments(Fake):
    def start(self, event: Any, more: Any) -> list[Block]:  # type: ignore[override]
        return [event, more]


class _Coroutine(Fake):
    async def prompt(self, event: Any) -> list[Block]:  # type: ignore[override]
        return [event]


class _ProviderWithArgument(Fake):
    def provider(self, name: str) -> str:
        return name


@pytest.mark.feature("connector-contract")
@pytest.mark.parametrize(
    ("name", "connector", "said"),
    [
        ("fake", _Without(), "refresh is not a method"),
        ("fake", _TwoArguments(), "start is not a method"),
        ("fake", _Coroutine(), "prompt is not a method"),
        ("fake", _ProviderWithArgument(), "provider is not a method"),
        ("fake", Fake(every=-1), "every is not"),
        ("fake", Fake(every=True), "every is not"),
        ("Not A Name", Fake(), "name 'Not A Name'"),
    ],
)
def test_an_object_that_breaks_the_contract_is_named_with_its_fault(name: str, connector: object, said: str) -> None:
    (fault,) = contract.faults(name, connector)
    assert fault.startswith(said)


@pytest.mark.feature("connector-contract")
def test_the_fake_and_the_project_rules_connector_hold_the_contract() -> None:
    assert contract.faults("fake", Fake()) == []
    assert contract.faults("project-rules", discovery.load("project-rules")) == []


@pytest.mark.feature("connector-contract")
@pytest.mark.parametrize("answer", ["text", None, [Block("one"), "two"], {"a": 1}])
def test_an_answer_that_is_no_sequence_of_blocks_is_refused(answer: object) -> None:
    with pytest.raises(ConnectorError):
        contract.blocks(answer)


@pytest.mark.feature("connector-contract")
@pytest.mark.parametrize(
    "parts",
    [
        {"text": None},
        {"text": "a", "title": 1},
        {"text": "a", "channel": b"news"},
        {"text": "a", "ttl": "5"},
        {"text": "a", "ttl": -1},
        {"text": "a", "severity": "loud"},
        {"text": "\ud800"},
    ],
)
def test_a_block_that_could_break_a_hook_is_never_made(parts: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        Block(**parts)


@pytest.mark.feature("connector-discovery")
def test_a_package_offers_a_connector_by_its_entry_point_and_cannot_take_the_name_of_our_own(install: Install) -> None:
    fake = Fake()
    install(fake=fake, project_rules=fake)
    assert sorted(discovery.installed()) == ["fake", "project-rules"]
    assert discovery.load("fake") is fake
    assert discovery.installed()["project-rules"].value == discovery.FIRST_PARTY["project-rules"]


def _raises(error: Exception) -> Callable[..., Any]:
    def step(*_given: object) -> Any:
        raise error

    return step


@pytest.mark.feature("connector-discovery")
def test_an_unknown_name_and_an_entry_point_that_fails_say_why(
    install: Install, monkeypatch: pytest.MonkeyPatch
) -> None:
    install(broken=object(), silent=None, failing=Fake())
    with pytest.raises(ConnectorError, match="no connector 'other' is installed; installed: broken, failing"):
        discovery.load("other")
    with pytest.raises(ConnectorError, match="'broken' breaks the contract: every is not"):
        discovery.load("broken")
    with pytest.raises(ConnectorError, match="'silent' does not load: it returned nothing"):
        discovery.load("silent")
    monkeypatch.setattr("importlib.metadata.EntryPoint.load", _raises(ImportError("token=abc")))
    with pytest.raises(ConnectorError, match="'failing' does not load: ImportError$"):
        discovery.load("failing")


@pytest.mark.feature("connector-discovery")
def test_a_step_that_fails_or_hangs_gives_its_reason_and_not_its_exception() -> None:
    import threading

    gate = threading.Event()
    late = attempt(gate.wait, seconds=0.05)
    gate.set()
    assert (late.answer, late.fault) == (None, "no answer within 0.05 seconds")
    failed = attempt(_raises(TimeoutError("inside")))
    assert (failed.fault, failed.detail) == ("TimeoutError", "inside")
    assert attempt(lambda: 7).answer == 7
    secret = "ghp_" + "a1B2" * 9
    assert secret not in attempt(_raises(OSError(f"refused with {secret}"))).detail


@pytest.mark.feature("connector-discovery")
def test_the_status_names_a_connector_that_does_not_load(home: Homes, tmp_path: Path) -> None:
    caller = Caller(home({"absent": {"every": 5}}), "s", str(tmp_path), "claude")
    row = host.status(caller, "absent")
    assert (row["every"], row["loaded"]) == (5, False)
    assert "no connector 'absent' is installed" in row["fault"]
