import argparse
import json
import socket
import sys
import threading
from collections.abc import Iterator
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest

from hooks.memory import embedding_process
from scripts.inbox.seats import DEFAULT_MATURITY, SeatMemory, SwarmCulture
from scripts.instruction_register import cli
from scripts.instruction_register.fakes import MemorySource
from scripts.instruction_register.model import Instruction, Outcome
from scripts.instruction_register.redis_store import RedisVectorStore
from scripts.instruction_register.swarm import reindex_culture
from scripts.instruction_register.swarm_sources import culture_entries
from scripts.swarm import instruction_cli
from scripts.swarm.cli_parser import build_parser

LINES = 50


class SilentGateway:
    def __init__(self) -> None:
        self.listener = socket.create_server(("127.0.0.1", 0))
        self.listener.settimeout(0.05)
        self.held: list[socket.socket] = []
        self.stopped = threading.Event()
        self.url = f"http://127.0.0.1:{self.listener.getsockname()[1]}"
        self.thread = threading.Thread(target=self.hold, daemon=True)
        self.thread.start()

    def hold(self) -> None:
        while not self.stopped.is_set():
            try:
                connection, _ = self.listener.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            self.held.append(connection)

    def close(self) -> None:
        self.stopped.set()
        self.thread.join(timeout=10)
        self.listener.close()
        for connection in self.held:
            connection.close()


class ShortWait:
    def __init__(self, opener: Any) -> None:
        self.opener = opener

    def open(self, request: Any, timeout: float) -> Any:
        return self.opener.open(request, timeout=0.2)


@pytest.fixture
def silent(monkeypatch: pytest.MonkeyPatch) -> Iterator[SilentGateway]:
    gateway = SilentGateway()
    real = embedding_process.no_redirect_opener
    monkeypatch.setattr(embedding_process, "no_redirect_opener", lambda: ShortWait(real()))
    for name, value in {
        "URL": gateway.url,
        "KEY": "test-key",
        "EMBED_MODEL": "test-embedding",
        "EMBED_DIMENSION": "2",
        "RERANK_MODEL": "test-rerank",
        "JUDGE_MODEL": "test-judge",
    }.items():
        monkeypatch.setenv(f"AGENTIHOOKS_INSTRUCTION_REGISTER_{name}", value)
    try:
        yield gateway
    finally:
        gateway.close()


@pytest.fixture
def client() -> Any:
    from fakeredis import FakeRedis

    return FakeRedis(decode_responses=True)


def culture_text(count: int = LINES) -> str:
    return "# Culture\n" + "".join(f"- guidance line {number}\n" for number in range(count))


def seed_notes(memory: SeatMemory, address: str, count: int, monkeypatch: pytest.MonkeyPatch) -> None:
    with monkeypatch.context() as unconfigured:
        unconfigured.delenv("AGENTIHOOKS_INSTRUCTION_REGISTER_KEY")
        for number in range(count):
            memory.learn(address, "engineer", f"note {number} because it holds", number)


@pytest.mark.feature("instruction-register-bounded-gateway")
def test_culture_set_over_a_silent_gateway_sends_one_request_and_lists_every_line(
    silent: SilentGateway, client: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    culture = SwarmCulture(client)
    text = culture_text()
    store: Any = SimpleNamespace(culture=culture, config=lambda slug: None)
    instruction_cli.culture(
        store, build_parser().parse_args(["probe", "culture", "set", "culture.md"]), lambda *_: text
    )
    assert len(silent.held) <= 1
    assert culture.get("probe") == text
    result = json.loads(capsys.readouterr().out)
    assert (result["swarm"], result["culture"]) == ("probe", "set")
    assert [item["text"] for item in result["failed"]] == [entry.text for entry in culture_entries(text)]
    assert all(item["reason"].startswith("embed: ") for item in result["failed"])
    outcomes = reindex_culture(culture, "probe")
    assert len(silent.held) <= 2
    assert [outcome.instruction for outcome in outcomes] == list(culture_entries(text))
    assert all(not outcome.stored and outcome.reason.startswith("embed: ") for outcome in outcomes)


@pytest.mark.feature("instruction-register-bounded-gateway")
def test_culture_add_over_a_silent_gateway_sends_one_request_and_keeps_every_line(
    silent: SilentGateway, client: Any
) -> None:
    culture = SwarmCulture(client)
    client.set(culture.key("probe"), culture_text())
    failed: list[Outcome] = []
    assert getattr(culture, "add")("probe", "new guidance", failed) == culture_text() + "- new guidance\n"
    assert len(silent.held) <= 1
    assert RedisVectorStore(client).references("swarm:probe:culture") == ()
    expected = [entry.text for entry in culture_entries(culture_text())] + ["- new guidance"]
    assert [outcome.instruction.text for outcome in failed] == expected
    assert all(outcome.reason.startswith("embed: ") and not outcome.stored for outcome in failed)


@pytest.mark.feature("instruction-register-bounded-gateway")
def test_learned_note_over_a_silent_gateway_sends_one_request_and_keeps_every_note(
    silent: SilentGateway, client: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    memory = SeatMemory(client)
    seed_notes(memory, "eng-1@probe", LINES, monkeypatch)
    assert silent.held == []
    failed: list[Outcome] = []
    number, retired = getattr(memory, "learn")(
        "eng-1@probe", "engineer", "newest because it holds", LINES, failed=failed
    )
    assert (number, retired) == (LINES + 1, ())
    assert len(silent.held) <= 1
    assert len(memory.learned("eng-1@probe")) == LINES + 1
    expected = [f"note {index} because it holds" for index in range(LINES)] + ["newest because it holds"]
    assert [outcome.instruction.text for outcome in failed] == expected
    assert all(outcome.reason.startswith("embed: ") and not outcome.stored for outcome in failed)


@pytest.mark.feature("instruction-register-bounded-gateway")
def test_culture_add_command_over_a_silent_gateway_prints_the_culture_and_every_failed_line(
    silent: SilentGateway, client: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    culture = SwarmCulture(client)
    client.set(culture.key("probe"), culture_text())
    store: Any = SimpleNamespace(culture=culture, config=lambda slug: None)
    arguments = build_parser().parse_args(["probe", "culture", "add", "new guidance"])
    instruction_cli.culture(store, arguments, lambda *_: "")
    assert len(silent.held) <= 1
    captured = capsys.readouterr()
    assert captured.out == culture_text() + "- new guidance\n"
    report = json.loads(captured.err)
    assert (report["swarm"], report["culture"]) == ("probe", "add")
    expected = [entry.text for entry in culture_entries(culture_text())] + ["- new guidance"]
    assert [item["text"] for item in report["failed"]] == expected
    assert all(item["reason"].startswith("embed: ") for item in report["failed"])


@pytest.mark.feature("instruction-register-bounded-gateway")
def test_learned_command_over_a_silent_gateway_lists_every_note_it_could_not_register(
    silent: SilentGateway, client: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.swarm import learned_cli

    memory = SeatMemory(client)
    seed_notes(memory, "eng-1@probe", LINES, monkeypatch)
    store: Any = SimpleNamespace(memory=memory)
    arguments = argparse.Namespace(text="newest because it holds", maturity=DEFAULT_MATURITY)
    learned_cli.learn(store, "eng-1@probe", "engineer", arguments, LINES)
    assert len(silent.held) <= 1
    result = json.loads(capsys.readouterr().out)
    assert [result[key] for key in ("seat", "learned", "maturity")] == [
        "eng-1@probe",
        "newest because it holds",
        DEFAULT_MATURITY,
    ]
    assert [item["ref"] for item in result["failed"]] == [str(number) for number in range(1, LINES + 2)]
    assert all(item["reason"].startswith("embed: ") for item in result["failed"])
    assert len(memory.learned("eng-1@probe")) == LINES + 1


@pytest.mark.feature("instruction-register-bounded-gateway")
def test_swarm_reindex_over_a_silent_gateway_sends_one_request_and_lists_every_line(
    silent: SilentGateway, client: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    culture = SwarmCulture(client)
    memory = SeatMemory(client)
    client.set(culture.key("probe"), culture_text())
    seed_notes(memory, "eng-1@probe", LINES // 2, monkeypatch)
    seed_notes(memory, "eng-2@probe", LINES // 2, monkeypatch)
    store: Any = SimpleNamespace(culture=culture, memory=memory)
    instruction_cli.reindex(store, build_parser().parse_args(["probe", "reindex"]))
    assert len(silent.held) <= 1
    result = json.loads(capsys.readouterr().out)
    assert result["indexed"] == 0
    assert len(result["failed"]) == 2 * LINES
    assert {item["text"] for item in result["failed"]} >= {"- guidance line 0", "note 0 because it holds"}
    assert all(item["reason"].startswith("embed: ") for item in result["failed"])
    assert client.get(culture.key("probe")) == culture_text()
    assert len(memory.learned("eng-1@probe")) == LINES // 2


@pytest.mark.feature("instruction-register-bounded-gateway")
def test_instructions_reindex_over_a_silent_gateway_sends_one_request(
    silent: SilentGateway, client: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from redis import Redis

    entries = [Instruction(f"rule-{number}", f"rule {number}") for number in range(LINES)]
    source = MemorySource({"rules": entries})
    module = ModuleType("bounded_instruction_source")
    monkeypatch.setattr(module, "make", lambda: source, raising=False)
    monkeypatch.setitem(sys.modules, module.__name__, module)
    monkeypatch.setattr(Redis, "from_url", lambda url, **options: client)
    monkeypatch.setenv("REDIS_URL", "redis://localhost:6379/9")
    assert cli.main(["reindex", "--namespace", "rules", "--source", "bounded_instruction_source:make"]) == 1
    assert len(silent.held) <= 1
    outcomes = json.loads(capsys.readouterr().out)
    assert [item["instruction"]["ref"] for item in outcomes] == [entry.ref for entry in entries]
    assert {item["reason"] for item in outcomes} == {"embed failed"}
    assert source.entries("rules") == tuple(entries)


@pytest.mark.feature("instruction-register-bounded-gateway")
def test_fail_fast_embedder_stops_calling_after_the_first_failure() -> None:
    from scripts.instruction_register import engine

    calls: list[str] = []

    class Flaky:
        def embed(self, text: str) -> tuple[float, ...]:
            calls.append(text)
            if text == "down":
                raise ValueError("instruction embedding request failed")
            return (1.0, 0.0)

    embedder = getattr(engine, "FailFastEmbedder")(Flaky())
    assert embedder.embed("up") == (1.0, 0.0)
    with pytest.raises(ValueError, match="instruction embedding request failed"):
        embedder.embed("down")
    with pytest.raises(ValueError) as error:
        embedder.embed("up")
    assert str(error.value) == "skipped after an earlier embedding failure: instruction embedding request failed"
    assert calls == ["up", "down"]


@pytest.mark.feature("instruction-register-bounded-gateway")
def test_fail_fast_embedder_names_an_unexplained_failure_by_its_type() -> None:
    from scripts.instruction_register.engine import FailFastEmbedder

    class Unexplained:
        def embed(self, text: str) -> tuple[float, ...]:
            if text == "down":
                raise TimeoutError()
            return (1.0, 0.0)

    embedder = FailFastEmbedder(Unexplained())
    assert embedder.embed("up") == (1.0, 0.0)
    assert embedder.failure == ""
    with pytest.raises(TimeoutError):
        embedder.embed("down")
    assert embedder.failure == "TimeoutError"
    with pytest.raises(ValueError) as error:
        embedder.embed("up")
    assert str(error.value) == "skipped after an earlier embedding failure: TimeoutError"
