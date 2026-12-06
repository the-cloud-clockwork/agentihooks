from types import SimpleNamespace
from typing import Any

import pytest

from scripts.inbox.seats import SeatMemory, SwarmCulture
from scripts.swarm import cli
from scripts.swarm.cli_parser import build_parser


@pytest.fixture
def store() -> Any:
    from fakeredis import FakeRedis

    client = FakeRedis(decode_responses=True)

    def config(slug: str) -> None:
        assert slug == "probe"

    return SimpleNamespace(memory=SeatMemory(client), culture=SwarmCulture(client), config=config)


@pytest.mark.feature("operator-rules-docs-culture")
def test_culture_show_still_prints_the_stored_culture(store: Any, capsys: pytest.CaptureFixture[str]) -> None:
    store.culture.redis.set(store.culture.key("probe"), "# Culture\n\n- keep shipping\n")
    cli.cmd_culture(store, build_parser().parse_args(["probe", "culture", "show"]))
    assert capsys.readouterr().out == "# Culture\n\n- keep shipping\n"


@pytest.mark.feature("operator-rules-docs-culture")
def test_culture_show_on_an_empty_culture_points_at_culture_set(
    store: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    cli.cmd_culture(store, build_parser().parse_args(["probe", "culture", "show"]))
    captured = capsys.readouterr()
    assert (captured.out, "culture set FILE" in captured.err) == ("", True)
