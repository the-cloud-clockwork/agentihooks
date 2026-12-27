"""A forced restart ends only a session in the seat's own pane; one anywhere else lives on and the seat starts anew."""

from collections.abc import Generator

import pytest

from scripts import terminate_agent
from scripts.feature_checks import quick_own_pane
from scripts.feature_checks.quick_own_pane import ELSEWHERE, NAME, PANES, SEAT, Computer
from scripts.quick import registry
from scripts.quick.layout import MASTER
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.fixture
def computer() -> Generator[Computer, None, None]:
    with quick_own_pane.computer() as found:
        yield found


@pytest.mark.feature("quick-end-checks-pane")
@pytest.mark.parametrize(("seat", "name"), [(SEAT, NAME), (MASTER, "probe-lead")])
def test_a_session_of_the_same_name_in_another_pane_lives_on(computer: Computer, seat: str, name: str) -> None:
    computer.runs(name, "by-hand", ELSEWHERE)
    assert computer.force(seat) == "started"
    assert computer.ids() == {"by-hand", "successor-1"}


@pytest.mark.feature("quick-end-checks-pane")
def test_the_seats_session_resumed_by_hand_in_another_pane_lives_on(computer: Computer) -> None:
    computer.runs("resumed", "first-writer", ELSEWHERE)
    computer.runs("stranger", "stranger", PANES[SEAT])
    assert computer.force() == "pane-busy"
    assert computer.ids() == {"first-writer", "stranger"}


@pytest.mark.feature("quick-end-checks-pane")
def test_the_same_pane_of_another_herdr_server_is_not_the_seats(computer: Computer) -> None:
    computer.runs(NAME, "other-server", PANES[SEAT], "other.sock")
    assert computer.force() == "started"
    assert computer.ids() == {"other-server", "successor-1"}


@pytest.mark.feature("quick-end-checks-pane")
def test_of_two_sessions_with_the_seats_name_the_one_in_its_pane_is_ended(computer: Computer) -> None:
    computer.runs(NAME, "by-hand", ELSEWHERE)
    computer.runs(NAME, "never-recorded", PANES[SEAT])
    assert computer.force() == "started"
    assert computer.ids() == {"by-hand", "successor-1"}


@pytest.mark.feature("quick-end-checks-pane")
def test_a_seat_with_no_recorded_pane_ends_no_session_outside_herdr(computer: Computer) -> None:
    registry.move(computer.folder, SEAT, "")
    computer.runs(NAME, "in-a-terminal", "", "")
    computer.force()
    assert "in-a-terminal" in computer.ids()


@pytest.mark.feature("quick-end-checks-pane")
@pytest.mark.parametrize(
    ("seat", "name", "session_id"),
    [
        (SEAT, NAME, "first-writer"),
        (MASTER, "probe-lead", "second-lead"),
        (MASTER, "whatever-he-called-it", "first-lead"),
    ],
)
def test_a_live_agent_is_replaced_in_its_own_pane(computer: Computer, seat: str, name: str, session_id: str) -> None:
    computer.runs(name, session_id, PANES[seat])
    assert computer.force(seat) == "started"
    assert computer.ids() == {"successor-1"}
    swarm = registry.load(computer.folder)
    found = swarm.seat(seat) if swarm else None
    assert found is not None
    assert (found.pane_id, found.session_id, found.state) == (PANES[seat], "successor-1", registry.READY)


@pytest.mark.feature("quick-end-checks-pane")
def test_the_fresh_check_fails_once_the_pane_is_not_asked(monkeypatch: pytest.MonkeyPatch) -> None:
    check = fresh_proof.CHECKS["quick-end-checks-pane"]
    assert check is quick_own_pane.spared and check()
    monkeypatch.setattr(terminate_agent, "in_pane", lambda items, pane: items)
    assert not check()
