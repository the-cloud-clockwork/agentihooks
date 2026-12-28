import ast
from pathlib import Path

import pytest
from nats.js import JetStreamContext

from scripts.stream_keeper import rights, service

KEEPER = Path(service.__file__).resolve().parent
LIBRARY = {
    "stream_info": ["$JS.API.STREAM.INFO.{}"],
    "get_msg": ["$JS.API.STREAM.MSG.GET.{}"],
    "subscribe": ["$JS.API.CONSUMER.CREATE.{}", "$JS.FC.{}.*.*"],
    "consumer_info": ["$JS.API.CONSUMER.INFO.{}.*"],
}


def asked() -> dict[str, str]:
    found = dict[str, str]()
    for path in sorted(KEEPER.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Call) and getattr(node.func, "attr", getattr(node.func, "id", "")) == "ask":
                subject, place = node.args[1], f"{path.name}:{node.lineno}"
                first = subject.values[0] if isinstance(subject, ast.JoinedStr) else subject
                text = first.value if isinstance(first, ast.Constant) and isinstance(first.value, str) else ""
                found[place] = text.removeprefix("STREAM.").removesuffix(".") if text.startswith("STREAM.") else ""
    return found


@pytest.mark.feature("keeper-acts-with-the-rights-it-names")
def test_an_acting_keeper_publishes_six_asks_and_its_reader_s_three_for_each_stream_and_on_its_subjects() -> None:
    kept = {"KV_swarm-records": ["$KV.swarm-records.>"], "EVENTS": ["events.>", "stops.>"]}

    assert rights.publishes(kept) == [
        "$JS.API.STREAM.INFO.EVENTS",
        "$JS.API.STREAM.MSG.GET.EVENTS",
        "$JS.API.STREAM.PEER.REMOVE.EVENTS",
        "$JS.API.STREAM.UPDATE.EVENTS",
        "$JS.API.STREAM.LEADER.STEPDOWN.EVENTS",
        "$JS.API.STREAM.PURGE.EVENTS",
        "$JS.API.CONSUMER.CREATE.EVENTS",
        "$JS.API.CONSUMER.INFO.EVENTS.*",
        "$JS.FC.EVENTS.*.*",
        "$JS.API.STREAM.INFO.KV_swarm-records",
        "$JS.API.STREAM.MSG.GET.KV_swarm-records",
        "$JS.API.STREAM.PEER.REMOVE.KV_swarm-records",
        "$JS.API.STREAM.UPDATE.KV_swarm-records",
        "$JS.API.STREAM.LEADER.STEPDOWN.KV_swarm-records",
        "$JS.API.STREAM.PURGE.KV_swarm-records",
        "$JS.API.CONSUMER.CREATE.KV_swarm-records",
        "$JS.API.CONSUMER.INFO.KV_swarm-records.*",
        "$JS.FC.KV_swarm-records.*.*",
        "$KV.swarm-records.>",
        "events.>",
        "stops.>",
    ]


@pytest.mark.feature("keeper-acts-with-the-rights-it-names")
def test_every_ask_of_the_keeper_s_own_code_is_one_its_rights_name_and_none_is_named_that_it_never_asks() -> None:
    found = asked()

    assert not sorted(place for place, ask in found.items() if ask not in rights.ASKS)
    assert set(found.values()) == set(rights.ASKS)
    api = {path.name: path.read_text().count("$JS.API") for path in sorted(KEEPER.glob("*.py"))}
    assert {name: count for name, count in api.items() if count and name != "rights.py"} == {"mend.py": 1}


def called() -> set[str]:
    library = {name for name in dir(JetStreamContext) if not name.startswith("_")}
    return {
        node.func.attr
        for path in sorted(KEEPER.rglob("*.py"))
        for node in ast.walk(ast.parse(path.read_text()))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in library
    }


@pytest.mark.feature("keeper-acts-with-the-rights-it-names")
def test_every_call_of_the_keeper_into_the_jetstream_library_publishes_only_what_its_rights_name() -> None:
    named = rights.publishes({"EVENTS": []})

    assert called() == set(LIBRARY)
    assert not [form for forms in LIBRARY.values() for form in forms if form.format("EVENTS") not in named]
