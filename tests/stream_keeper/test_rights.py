import ast
from pathlib import Path

import pytest

from scripts.stream_keeper import rights, service

KEEPER = Path(service.__file__).resolve().parent


def asked() -> dict[str, str]:
    found = dict[str, str]()
    for path in sorted(KEEPER.glob("*.py")):
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Call) and getattr(node.func, "attr", getattr(node.func, "id", "")) == "ask":
                subject, place = node.args[1], f"{path.name}:{node.lineno}"
                first = subject.values[0] if isinstance(subject, ast.JoinedStr) else subject
                text = first.value if isinstance(first, ast.Constant) and isinstance(first.value, str) else ""
                found[place] = text.removeprefix("STREAM.").removesuffix(".") if text.startswith("STREAM.") else ""
    return found


@pytest.mark.feature("keeper-acts-with-the-rights-it-names")
def test_an_acting_keeper_publishes_its_six_asks_for_each_stream_and_on_each_stream_s_own_subjects() -> None:
    kept = {"KV_swarm-records": ["$KV.swarm-records.>"], "EVENTS": ["events.>", "stops.>"]}

    assert rights.publishes(kept) == [
        "$JS.API.STREAM.INFO.EVENTS",
        "$JS.API.STREAM.MSG.GET.EVENTS",
        "$JS.API.STREAM.PEER.REMOVE.EVENTS",
        "$JS.API.STREAM.UPDATE.EVENTS",
        "$JS.API.STREAM.LEADER.STEPDOWN.EVENTS",
        "$JS.API.STREAM.PURGE.EVENTS",
        "$JS.API.STREAM.INFO.KV_swarm-records",
        "$JS.API.STREAM.MSG.GET.KV_swarm-records",
        "$JS.API.STREAM.PEER.REMOVE.KV_swarm-records",
        "$JS.API.STREAM.UPDATE.KV_swarm-records",
        "$JS.API.STREAM.LEADER.STEPDOWN.KV_swarm-records",
        "$JS.API.STREAM.PURGE.KV_swarm-records",
        "$KV.swarm-records.>",
        "events.>",
        "stops.>",
    ]
    assert rights.HEARS == "_INBOX.>"


@pytest.mark.feature("keeper-acts-with-the-rights-it-names")
def test_every_ask_of_the_keeper_s_own_code_is_one_its_rights_name_and_none_is_named_that_it_never_asks() -> None:
    found = asked()

    assert not sorted(place for place, ask in found.items() if ask not in rights.ASKS)
    assert set(found.values()) == set(rights.ASKS)
    api = [path.name for path in sorted(KEEPER.glob("*.py")) for _ in range(path.read_text().count("$JS.API"))]
    assert api == ["mend.py", "rights.py"]
