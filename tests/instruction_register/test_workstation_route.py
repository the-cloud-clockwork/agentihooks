import argparse
import io
import json
import urllib.request
from types import SimpleNamespace
from typing import Any

import pytest

from hooks.memory import embedding_process
from hooks.memory.embeddings import EmbeddingModel
from scripts.inbox.seats import SeatMemory, SwarmCulture
from scripts.instruction_register import gateway
from scripts.instruction_register import swarm as registers
from scripts.instruction_register.engine import Register
from scripts.instruction_register.fakes import MemoryEmbedder, MemoryJudge, MemoryReranker
from scripts.instruction_register.model import Candidate, Instruction
from scripts.instruction_register.ports import Source
from scripts.instruction_register.redis_store import RedisVectorStore
from scripts.instruction_register.swarm_sources import culture_entries
from scripts.swarm.instruction_cli import culture
from scripts.swarm.learned_cli import learn


@pytest.fixture
def wire(monkeypatch: pytest.MonkeyPatch) -> list[urllib.request.Request]:
    requests: list[urllib.request.Request] = []
    for name, value in {
        "URL": "https://gateway.example/v1",
        "KEY": "test-route-key",
        "EMBED_MODEL": "route-embedding",
        "EMBED_DIMENSION": "2",
        "RERANK_MODEL": "route-rerank",
        "JUDGE_MODEL": "route-judge",
    }.items():
        monkeypatch.setenv(f"AGENTIHOOKS_INSTRUCTION_REGISTER_{name}", value)

    def open_request(request: urllib.request.Request, timeout: int) -> io.BytesIO:
        assert timeout == 30
        requests.append(request)
        assert isinstance(request.data, bytes)
        body = json.loads(request.data)
        if request.full_url.endswith("/embeddings"):
            reply = {"model": body["model"], "data": [{"index": 0, "embedding": [1.0, 0.0]}]}
        else:
            content = (
                {"scores": [{"index": 0, "relevance_score": 0.8}]}
                if body["model"] == "route-rerank"
                else {"verdicts": [{"index": 0, "verdict": "replace"}]}
            )
            reply = {"choices": [{"message": {"content": json.dumps(content)}}]}
        return io.BytesIO(json.dumps(reply).encode())

    opener = SimpleNamespace(open=open_request)
    monkeypatch.setattr(embedding_process, "no_redirect_opener", lambda: opener)
    monkeypatch.setattr(gateway, "no_redirect_opener", lambda: opener)
    return requests


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> Any:
    from fakeredis import FakeRedis

    client = FakeRedis(decode_responses=True)
    monkeypatch.setenv("AGENTIHOOKS_INSTRUCTION_REGISTER_KEY", "test-route-key")
    monkeypatch.setenv("AGENTIHOOKS_INSTRUCTION_REGISTER_EMBED_DIMENSION", "2")
    monkeypatch.setenv("AGENTIHOOKS_INSTRUCTION_REGISTER_URL", "https://gateway.example/v1")
    return SimpleNamespace(memory=SeatMemory(client), culture=SwarmCulture(client), config=lambda slug: None)


@pytest.fixture
def successful_registration(monkeypatch: pytest.MonkeyPatch) -> None:
    def build(client: Any, source: Source) -> Register:
        vectors = {entry.text: (1.0, 0.0) for entry in source.entries("")}
        return Register(MemoryEmbedder(vectors), MemoryReranker(), MemoryJudge(), RedisVectorStore(client), source)

    monkeypatch.setattr(registers, "build", build)


@pytest.mark.feature("instruction-register-workstation-route")
def test_default_shared_embedding_headers_remain_unchanged(wire: list[urllib.request.Request]) -> None:
    provider = embedding_process.Provider(
        EmbeddingModel("route-embedding", 2), "https://gateway.example/v1/embeddings", "test-route-key"
    )
    assert provider.embed(["guidance"]) == [[1.0, 0.0]]
    assert len(wire) == 1
    assert dict(wire[0].header_items()) == {
        "Authorization": "Bearer test-route-key",
        "Content-type": "application/json",
    }
    assert wire[0].get_method() == "POST"
    payload = wire[0].data
    assert isinstance(payload, bytes)
    assert json.loads(payload) == {"model": "route-embedding", "input": ["guidance"]}


@pytest.mark.feature("instruction-register-workstation-route")
@pytest.mark.parametrize("adapter", ["embedding", "rerank", "judge"])
def test_instruction_requests_identify_agentihooks(wire: list[urllib.request.Request], adapter: str) -> None:
    candidate = Candidate(Instruction("old", "old guidance"), 1.0)
    if adapter == "embedding":
        assert gateway.GatewayEmbedder().embed("new guidance") == (1.0, 0.0)
    elif adapter == "rerank":
        assert gateway.GatewayReranker().rerank("new guidance", (candidate,), 1) == (
            Candidate(candidate.instruction, 0.8),
        )
    else:
        assert gateway.ChatJudge().judge("new guidance", (candidate,)) == ("old",)
    assert len(wire) == 1
    assert wire[0].get_header("User-agent") == "agentihooks"
    assert wire[0].get_header("Authorization") == "Bearer test-route-key"
    assert wire[0].get_header("Content-type") == "application/json"
    assert wire[0].get_method() == "POST"


ID_NAME, PART_NAME = "SWARM_ACCESS_CLIENT_ID", "SWARM_ACCESS_CLIENT_SECRET"
ACCESS = {ID_NAME: "i1", PART_NAME: "p2"}
GATEWAY_URL = "https://llm.homeofanton.com/v1"


def _call_adapter(adapter: str) -> None:
    candidate = Candidate(Instruction("old", "old guidance"), 1.0)
    if adapter == "embedding":
        gateway.GatewayEmbedder().embed("new guidance")
    elif adapter == "rerank":
        gateway.GatewayReranker().rerank("new guidance", (candidate,), 1)
    else:
        gateway.ChatJudge().judge("new guidance", (candidate,))


def _access_headers(request: urllib.request.Request) -> dict[str, str]:
    return {name.lower(): value for name, value in request.header_items() if name.lower().startswith("cf-access")}


@pytest.mark.feature("instruction-register-workstation-key")
@pytest.mark.parametrize("adapter", ["embedding", "rerank", "judge"])
def test_instruction_requests_carry_the_access_service_token(
    wire: list[urllib.request.Request], adapter: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_INSTRUCTION_REGISTER_URL", GATEWAY_URL)
    for name, value in ACCESS.items():
        monkeypatch.setenv(name, value)

    _call_adapter(adapter)

    assert len(wire) == 1
    assert wire[0].full_url.startswith(GATEWAY_URL)
    assert _access_headers(wire[0]) == {"cf-access-client-id": "i1", "cf-access-client-secret": "p2"}
    assert wire[0].get_header("Authorization") == "Bearer test-route-key"
    assert wire[0].get_header("User-agent") == "agentihooks"


@pytest.mark.feature("instruction-register-workstation-key")
@pytest.mark.parametrize("adapter", ["embedding", "rerank", "judge"])
@pytest.mark.parametrize(
    ("url", "access"),
    [
        ("http://litellm.anton-prod.svc:4000/v1", ACCESS),
        ("https://gateway.example/v1", ACCESS),
        (GATEWAY_URL, {ID_NAME: "i1"}),
        (GATEWAY_URL, {PART_NAME: "p2"}),
        (GATEWAY_URL, {}),
    ],
)
def test_instruction_requests_send_no_access_headers_off_the_built_in_gateway_or_without_both_parts(
    wire: list[urllib.request.Request],
    adapter: str,
    url: str,
    access: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_INSTRUCTION_REGISTER_URL", url)
    for name in ACCESS:
        monkeypatch.delenv(name, raising=False)
    for name, value in access.items():
        monkeypatch.setenv(name, value)

    _call_adapter(adapter)

    assert len(wire) == 1
    assert wire[0].full_url.startswith(url)
    assert _access_headers(wire[0]) == {}


@pytest.mark.feature("instruction-register-workstation-key")
def test_provider_repr_hides_its_extra_headers() -> None:
    provider = embedding_process.Provider(
        EmbeddingModel("route-embedding", 2),
        "https://gateway.example/v1/embeddings",
        "test-route-key",
        headers=(("CF-Access-Client-Id", "i1"), ("CF-Access-Client-Secret", "p2-hidden")),
    )

    assert "p2-hidden" not in repr(provider)


@pytest.mark.feature("instruction-register-workstation-route")
def test_successful_note_command_keeps_output_and_source(
    store: Any, successful_registration: None, capsys: pytest.CaptureFixture[str]
) -> None:
    learn(
        store,
        "eng-1@probe",
        "engineer@probe",
        argparse.Namespace(text="guidance because useful", maturity="insight"),
        10,
    )
    result = capsys.readouterr()
    assert json.loads(result.out) == {
        "seat": "eng-1@probe",
        "learned": "guidance because useful",
        "maturity": "insight",
    }
    assert result.err == ""
    assert store.memory.learned("eng-1@probe") == [
        {
            "occupant": "engineer@probe",
            "text": "guidance because useful",
            "at": 10,
            "maturity": "insight",
            "ends_at": 604_800_010,
        }
    ]


@pytest.mark.feature("instruction-register-workstation-route")
def test_successful_culture_command_keeps_output_and_source(
    store: Any, successful_registration: None, capsys: pytest.CaptureFixture[str]
) -> None:
    culture(store, argparse.Namespace(slug="probe", action="add", text="current guidance"), lambda path, label: "")
    result = capsys.readouterr()
    assert result.out == "- current guidance\n"
    assert result.err == ""
    assert store.culture.get("probe") == result.out


@pytest.mark.feature("instruction-register-workstation-route")
@pytest.mark.parametrize(
    "setting,value,reason",
    [
        ("KEY", "", "instruction gateway is not configured"),
        ("EMBED_DIMENSION", "invalid-private-detail", "configuration failed"),
        ("URL", "invalid-private-detail", "configuration failed"),
    ],
)
def test_note_command_reports_configuration_skip(
    store: Any,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    setting: str,
    value: str,
    reason: str,
) -> None:
    monkeypatch.setenv(f"AGENTIHOOKS_INSTRUCTION_REGISTER_{setting}", value)
    learn(
        store,
        "eng-1@probe",
        "engineer@probe",
        argparse.Namespace(text="guidance because useful", maturity="insight"),
        10,
    )
    result = capsys.readouterr()
    report = json.loads(result.out)
    assert len(report["failed"]) == 1
    assert report["failed"][0]["reason"] == reason
    assert report["failed"][0] == {"ref": "1", "text": "guidance because useful", "reason": reason}
    assert store.memory.learned("eng-1@probe")[0]["text"] == "guidance because useful"
    assert "test-route-key" not in result.out + result.err
    assert "invalid-private-detail" not in result.out + result.err


@pytest.mark.feature("instruction-register-workstation-route")
@pytest.mark.parametrize(
    "setting,value,reason",
    [
        ("KEY", "", "instruction gateway is not configured"),
        ("EMBED_DIMENSION", "invalid-private-detail", "configuration failed"),
        ("URL", "invalid-private-detail", "configuration failed"),
    ],
)
def test_culture_command_reports_configuration_skip(
    store: Any,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    setting: str,
    value: str,
    reason: str,
) -> None:
    monkeypatch.setenv(f"AGENTIHOOKS_INSTRUCTION_REGISTER_{setting}", value)
    culture(store, argparse.Namespace(slug="probe", action="add", text="current guidance"), lambda path, label: "")
    result = capsys.readouterr()
    assert result.out == "- current guidance\n"
    assert reason in result.err
    assert store.culture.get("probe") == result.out
    assert "test-route-key" not in result.out + result.err
    assert "invalid-private-detail" not in result.out + result.err


@pytest.mark.feature("instruction-register-workstation-route")
@pytest.mark.parametrize(
    "setting,value,reason",
    [
        ("KEY", "", "instruction gateway is not configured"),
        ("EMBED_DIMENSION", "invalid-private-detail", "configuration failed"),
        ("URL", "invalid-private-detail", "configuration failed"),
    ],
)
def test_note_command_reports_every_unindexed_note_on_a_configuration_skip(
    store: Any,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    setting: str,
    value: str,
    reason: str,
) -> None:
    monkeypatch.setenv(f"AGENTIHOOKS_INSTRUCTION_REGISTER_{setting}", value)
    for at, text in enumerate(("indexed guidance because kept", "earlier guidance because skipped"), 10):
        learn(store, "eng-1@probe", "engineer@probe", argparse.Namespace(text=text, maturity="insight"), at)
    RedisVectorStore(store.memory.redis).put(
        "swarm:probe:seat:eng-1@probe", Instruction("1", "indexed guidance because kept"), (1.0, 0.0)
    )
    capsys.readouterr()
    learn(
        store,
        "eng-1@probe",
        "engineer@probe",
        argparse.Namespace(text="new guidance because useful", maturity="insight"),
        12,
    )
    result = capsys.readouterr()
    assert json.loads(result.out)["failed"] == [
        {"ref": "2", "text": "earlier guidance because skipped", "reason": reason},
        {"ref": "3", "text": "new guidance because useful", "reason": reason},
    ]
    assert "test-route-key" not in result.out + result.err
    assert "invalid-private-detail" not in result.out + result.err


@pytest.mark.feature("instruction-register-workstation-route")
@pytest.mark.parametrize(
    "setting,value,reason",
    [
        ("KEY", "", "instruction gateway is not configured"),
        ("EMBED_DIMENSION", "invalid-private-detail", "configuration failed"),
        ("URL", "invalid-private-detail", "configuration failed"),
    ],
)
def test_culture_command_reports_every_unindexed_line_on_a_configuration_skip(
    store: Any,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    setting: str,
    value: str,
    reason: str,
) -> None:
    monkeypatch.setenv(f"AGENTIHOOKS_INSTRUCTION_REGISTER_{setting}", value)
    for text in ("indexed guidance", "earlier guidance"):
        culture(store, argparse.Namespace(slug="probe", action="add", text=text), lambda path, label: "")
    indexed = culture_entries("- indexed guidance")[0]
    RedisVectorStore(store.culture.redis).put("swarm:probe:culture", indexed, (1.0, 0.0))
    capsys.readouterr()
    culture(store, argparse.Namespace(slug="probe", action="add", text="new guidance"), lambda path, label: "")
    result = capsys.readouterr()
    assert result.out == "- indexed guidance\n- earlier guidance\n- new guidance\n"
    assert json.loads(result.err)["failed"] == [
        {"ref": culture_entries("- earlier guidance")[0].ref, "text": "- earlier guidance", "reason": reason},
        {"ref": culture_entries("- new guidance")[0].ref, "text": "- new guidance", "reason": reason},
    ]
    assert "test-route-key" not in result.out + result.err
    assert "invalid-private-detail" not in result.out + result.err
