import json

import pytest

from scripts.instruction_register import cli, gateway
from scripts.instruction_register.engine import Register
from scripts.instruction_register.fakes import MemorySource, MemoryVectorStore
from scripts.instruction_register.model import Instruction
from tests.instruction_register.test_gateway import GatewayServer
from tests.instruction_register.test_gateway import server as server


@pytest.fixture
def registration(monkeypatch: pytest.MonkeyPatch) -> tuple[MemorySource, MemoryVectorStore, list[str]]:
    source = MemorySource({"rules": [Instruction("old", "old rule"), Instruction("new", "new rule")]})
    store = MemoryVectorStore()
    store.put("rules", Instruction("old", "old rule"), (1.0, 0.0))
    engine = Register(gateway.GatewayEmbedder(), gateway.GatewayReranker(), gateway.ChatJudge(), store, source)

    def load_source(spec: str) -> MemorySource:
        assert spec == "fixture:make"
        return source

    def build(given: object) -> Register:
        assert given is source
        return engine

    monkeypatch.setattr(cli, "source", load_source)
    monkeypatch.setattr(cli, "build", build)
    command = ["register", "--namespace", "rules", "--source", "fixture:make", "--text", "new rule", "--ref", "new"]
    return source, store, command


@pytest.mark.feature("instruction-register-judge-outage-retry")
def test_judge_outage_is_retryable_with_the_same_reference(
    server: GatewayServer,
    registration: tuple[MemorySource, MemoryVectorStore, list[str]],
    capsys: pytest.CaptureFixture[str],
) -> None:
    source, store, command = registration
    server.responses["/chat/completions:test-judge"] = (503, {"error": "private outage detail"})

    assert cli.main(command) == 1
    assert json.loads(capsys.readouterr().out) == {
        "instruction": {"ref": "new", "text": "new rule"},
        "removed": [],
        "pending": [],
        "stored": True,
        "reason": "selection failed",
        "kept": [],
    }
    assert source.entries("rules") == (Instruction("old", "old rule"), Instruction("new", "new rule"))
    assert store.vectors["rules"] == {
        "old": (Instruction("old", "old rule"), (1.0, 0.0)),
        "new": (Instruction("new", "new rule"), (1.0, 0.0)),
    }
    assert store.registration("rules", "new") is None

    del server.responses["/chat/completions:test-judge"]
    assert cli.main(command) == 0
    assert json.loads(capsys.readouterr().out) == {
        "instruction": {"ref": "new", "text": "new rule"},
        "removed": ["old"],
        "pending": [],
        "stored": True,
        "reason": "",
        "kept": [],
    }
    assert source.entries("rules") == (Instruction("new", "new rule"),)
    assert store.vectors["rules"] == {"new": (Instruction("new", "new rule"), (1.0, 0.0))}
    checkpoint = store.registration("rules", "new")
    assert checkpoint is not None and checkpoint.completed
    assert [body["model"] for _, body, _ in server.requests] == [
        "test-embedding",
        "test-rerank",
        "test-judge",
        "test-embedding",
        "test-rerank",
        "test-judge",
    ]


@pytest.mark.feature("instruction-register-judge-outage-retry")
def test_successful_empty_judgment_completes_registration(
    server: GatewayServer,
    registration: tuple[MemorySource, MemoryVectorStore, list[str]],
    capsys: pytest.CaptureFixture[str],
) -> None:
    source, store, command = registration
    server.responses["/chat/completions:test-judge"] = (
        200,
        {"choices": [{"message": {"content": '{"superseded": []}'}}]},
    )
    assert cli.main(command) == 0
    outcome = json.loads(capsys.readouterr().out)
    assert outcome["removed"] == []
    assert outcome["reason"] == ""
    checkpoint = store.registration("rules", "new")
    assert checkpoint is not None and checkpoint.completed
    assert source.entries("rules") == (Instruction("old", "old rule"), Instruction("new", "new rule"))
    assert set(store.references("rules")) == {"old", "new"}
    requests = list(server.requests)
    assert [body["model"] for _, body, _ in requests] == ["test-embedding", "test-rerank", "test-judge"]

    server.responses["/chat/completions:test-judge"] = (503, {"error": "private outage detail"})
    assert cli.main(command) == 0
    assert json.loads(capsys.readouterr().out) == outcome
    assert server.requests == requests
    assert store.registration("rules", "new") == checkpoint
    assert source.entries("rules") == (Instruction("old", "old rule"), Instruction("new", "new rule"))
    assert set(store.references("rules")) == {"old", "new"}
