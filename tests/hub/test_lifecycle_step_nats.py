"""An exit returns its claim the same on Redis, by the script, and on NATS records, by the step."""

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from scripts.hub.lifecycle import release_claim
from tests.events.nats_server import running
from tests.inbox.records_backend import hold, opened

FILES = ("tests/hub/test_lifecycle.py", "tests/hub/test_dead_resume_hub.py")
WAITS_FOR_A_SCRIPT = """
test_lifecycle.py::test_a_replacement_during_slot_return_aborts_the_whole_retirement
test_lifecycle.py::test_the_default_slot_return_makes_the_account_available_again
test_dead_resume_hub.py::test_a_hub_admitted_agent_resumes_the_conversation_and_overlays_its_start_recorded
"""
LEFT_OUT = [f"tests/hub/{name}" for name in WAITS_FOR_A_SCRIPT.split()]


@pytest.fixture(scope="module")
def url(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    with running(tmp_path_factory.mktemp("exits") / "nats") as found:
        yield found


@pytest.fixture(params=["redis", "records"])
def client(request: pytest.FixtureRequest) -> Iterator[Any]:
    import fakeredis

    if request.param == "redis":
        yield fakeredis.FakeRedis(decode_responses=True)
        return
    with opened(request.getfixturevalue("url"), "exits") as records:
        yield records


@pytest.mark.feature("lifecycle-on-records")
def test_a_claim_is_released_only_for_its_holder_inside_the_transaction(client: Any) -> None:
    client.set("claim", "engineer")
    answers: list[list[int]] = []
    for name in ("successor", "engineer", "engineer"):
        with client.pipeline() as pipe:
            pipe.watch("agents")
            pipe.multi()
            release_claim(pipe, "claim", name)
            pipe.hset("agents", name, "gone")
            answers.append(pipe.execute())
    assert answers == [[0, 1], [1, 1], [0, 0]]
    assert client.get("claim") is None


@pytest.mark.feature("lifecycle-on-records")
@pytest.mark.parametrize("name", FILES)
def test_the_exit_tests_hold_on_records(url: str, name: str, tmp_path: Path) -> None:
    hold(url, name, tmp_path / "stored", LEFT_OUT)
