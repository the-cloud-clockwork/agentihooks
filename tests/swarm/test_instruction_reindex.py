import json
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.inbox.seats import SeatMemory, SwarmCulture
from scripts.instruction_register import swarm as registers
from scripts.instruction_register.engine import Register
from scripts.instruction_register.fakes import MemoryEmbedder, MemoryJudge, MemoryReranker
from scripts.instruction_register.ports import Source
from scripts.instruction_register.redis_store import RedisVectorStore
from scripts.swarm import cli
from scripts.swarm.cli_parser import build_parser

pytestmark = pytest.mark.feature("swarm-instruction-register-stores")


def test_culture_add_accepts_one_instruction_line() -> None:
    args = build_parser().parse_args(["probe", "culture", "add", "use current guidance"])
    assert (args.command, args.action, args.text) == ("culture", "add", "use current guidance")


def test_swarm_reindex_has_an_explicit_handler() -> None:
    args: Any = build_parser().parse_args(["probe", "reindex"])
    assert args.command == "reindex"
    assert callable(args.handler)


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> Any:
    from fakeredis import FakeRedis

    client = FakeRedis(decode_responses=True)

    def build(client: Any, source: Source) -> Register:
        embeddings = {entry.text: (1.0, 0.0) for entry in source.entries("")}
        return Register(MemoryEmbedder(embeddings), MemoryReranker(), MemoryJudge(), RedisVectorStore(client), source)

    def config(slug: str) -> None:
        assert slug == "probe"

    monkeypatch.setattr(registers, "build", build)
    return SimpleNamespace(memory=SeatMemory(client), culture=SwarmCulture(client), config=config)


def test_reindex_command_indexes_current_culture_and_only_active_notes(
    store: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    store.memory.learn("eng-1@probe", "engineer", "current because needed", 10)
    store.memory.learn("eng-1@probe", "engineer", "retired because outdated", 11)
    store.memory.retire("eng-1@probe", 2, "master", "because outdated", 20)
    store.culture.set("probe", "# Culture\n\n- current guidance\n")
    args: Any = build_parser().parse_args(["probe", "reindex"])
    args.handler(store, args)
    assert json.loads(capsys.readouterr().out) == {"swarm": "probe", "indexed": 2, "failed": []}


def test_culture_add_dispatch_preserves_quarantine_and_prints_the_new_text(
    store: Any, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    args = build_parser().parse_args(["probe", "culture", "add", "current guidance"])
    cli.cmd_culture(store, args)
    assert capsys.readouterr().out == "- current guidance\n"
    monkeypatch.setattr(cli.quarantine, "patch_refusal", lambda text: "withheld instruction")
    with pytest.raises(cli.SwarmError, match="withheld instruction"):
        cli.cmd_culture(store, args)
    assert store.culture.get("probe") == "- current guidance\n"
