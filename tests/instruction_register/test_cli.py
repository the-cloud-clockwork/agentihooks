import json
import sys
from types import ModuleType
from unittest.mock import Mock

import pytest

from scripts import cli_delegates, cli_help
from scripts.instruction_register import cli, gateway
from scripts.instruction_register.engine import Register
from scripts.instruction_register.fakes import MemorySource, MemoryVectorStore
from scripts.instruction_register.model import Candidate, Instruction, Outcome
from tests.instruction_register.test_gateway import GatewayServer
from tests.instruction_register.test_gateway import server as server


@pytest.mark.feature("instruction-register-gateway-cli")
def test_existing_delegate_stays_lazy_and_help_keeps_usage() -> None:
    from scripts.ledger_knowledge import cli as knowledge_cli

    assert cli_delegates.DELEGATED_CLIS["knowledge"] == "scripts.ledger_knowledge.cli"
    assert cli_delegates.delegated_cli(["knowledge", "ask"]) is knowledge_cli.main
    assert cli_delegates.delegated_cli([]) is None
    assert "Quick start:" in cli_help.USAGE


@pytest.mark.feature("instruction-register-gateway-cli")
def test_instructions_is_a_delegated_command() -> None:
    assert cli_delegates.DELEGATED_CLIS.get("instructions") == "scripts.instruction_register.cli"
    assert cli_delegates.delegated_cli(["instructions", "search"]) is getattr(cli, "main")
    assert "agentihooks instructions" in cli_help.USAGE


@pytest.mark.feature("instruction-register-gateway-cli")
def test_cli_register_search_and_reindex_use_fake_gateway(
    server: GatewayServer, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    source = MemorySource({"rules": [Instruction("old", "old rule"), Instruction("new", "new rule")]})
    store = MemoryVectorStore()
    store.put("rules", Instruction("old", "old rule"), (1.0, 0.0))
    engine = Register(
        getattr(gateway, "GatewayEmbedder")(),
        getattr(gateway, "GatewayReranker")(),
        getattr(gateway, "ChatJudge")(),
        store,
        source,
    )
    module = ModuleType("instruction_source_fixture")
    monkeypatch.setattr(module, "make", lambda: source, raising=False)
    monkeypatch.setitem(sys.modules, module.__name__, module)

    def build(given: object) -> Register:
        assert given is source
        return engine

    monkeypatch.setattr(cli, "build", build)
    common = ["--namespace", "rules", "--source", "instruction_source_fixture:make"]
    main = getattr(cli, "main")
    assert main(["register", *common, "--text", "new rule", "--ref", "new"]) == 0
    assert json.loads(capsys.readouterr().out) == {
        "instruction": {"ref": "new", "text": "new rule"},
        "removed": ["old"],
        "pending": [],
        "stored": True,
        "reason": "",
        "kept": [],
    }
    assert source.entries("rules") == (Instruction("new", "new rule"),)
    assert main(["search", *common, "--text", "query", "--limit", "1"]) == 0
    assert json.loads(capsys.readouterr().out) == [{"instruction": {"ref": "new", "text": "new rule"}, "score": 0.8}]
    assert main(["reindex", *common]) == 0
    assert json.loads(capsys.readouterr().out) == [
        {
            "instruction": {"ref": "new", "text": "new rule"},
            "removed": [],
            "pending": [],
            "stored": True,
            "reason": "",
            "kept": [],
        }
    ]


@pytest.mark.feature("instruction-register-gateway-cli")
def test_cli_reports_failed_registration_without_leaking_keys(
    server: GatewayServer, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    engine = Register(
        getattr(gateway, "GatewayEmbedder")(),
        getattr(gateway, "GatewayReranker")(),
        getattr(gateway, "ChatJudge")(),
        MemoryVectorStore(),
        MemorySource({}),
    )
    server.responses["/embeddings"] = (403, {"error": "test-key"})
    monkeypatch.setattr(cli, "source", lambda spec: MemorySource({}))
    monkeypatch.setattr(cli, "build", lambda given: engine)
    assert (
        getattr(cli, "main")(
            ["register", "--namespace", "rules", "--source", "fixture:make", "--text", "new", "--ref", "new"]
        )
        == 1
    )
    result = capsys.readouterr()
    assert json.loads(result.out)["reason"] == "embed failed"
    assert "test-key" not in result.out + result.err


@pytest.mark.feature("instruction-register-gateway-cli")
@pytest.mark.parametrize("spec", ["missing", ":make", "builtins:", "a:b:c", "builtins:missing", "builtins:str"])
def test_cli_refuses_invalid_sources(spec: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert getattr(cli, "main")(["reindex", "--namespace", "rules", "--source", spec]) == 1
    assert capsys.readouterr().err == "instructions: source must be a module:factory providing entries and remove\n"


@pytest.mark.feature("instruction-register-gateway-cli")
@pytest.mark.parametrize("module", ["missing_module", "missing_package.instructions"])
def test_cli_names_a_source_module_the_interpreter_cannot_import(
    module: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert getattr(cli, "main")(["reindex", "--namespace", "rules", "--source", f"{module}:make"]) == 1
    assert capsys.readouterr().err == (
        f"instructions: source module {module} cannot be imported by the agentihooks interpreter\n"
    )


@pytest.mark.feature("instruction-register-gateway-cli")
def test_cli_names_a_missing_redis_url(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    module = ModuleType("instruction_source_without_redis")
    monkeypatch.setattr(module, "make", lambda: MemorySource({}), raising=False)
    monkeypatch.setitem(sys.modules, module.__name__, module)
    monkeypatch.delenv("REDIS_URL", raising=False)
    assert getattr(cli, "main")(["reindex", "--namespace", "rules", "--source", f"{module.__name__}:make"]) == 1
    assert capsys.readouterr().err == "instructions: REDIS_URL is not set\n"


@pytest.mark.feature("instruction-register-gateway-cli")
@pytest.mark.parametrize("args", [[], ["register"], ["search", "--namespace", "rules"]])
def test_cli_requires_its_arguments(args: list[str]) -> None:
    with pytest.raises(SystemExit) as error:
        getattr(cli, "main")(args)
    assert error.value.code == 2


@pytest.mark.feature("instruction-register-gateway-cli")
def test_cli_help_names_the_invocation(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as error:
        getattr(cli, "main")(["--help"])
    assert error.value.code == 0
    output = capsys.readouterr().out
    assert output.startswith("usage: agentihooks instructions ")
    assert "register" in output and "search" in output and "reindex" in output


@pytest.mark.feature("instruction-register-gateway-cli")
def test_builder_uses_the_invocation_redis_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    from redis import Redis

    from scripts.instruction_register import engine as register_engine

    calls: list[tuple[str, bool, float, float]] = []
    client = object()
    given = MemorySource({})

    def connect(url: str, decode_responses: bool, socket_timeout: float, socket_connect_timeout: float) -> object:
        calls.append((url, decode_responses, socket_timeout, socket_connect_timeout))
        return client

    monkeypatch.setattr(Redis, "from_url", connect)
    monkeypatch.delenv("REDIS_SOCKET_TIMEOUT", raising=False)
    for number, timeout in ((7, None), (8, "2.5")):
        monkeypatch.setenv("REDIS_URL", f"redis://localhost:6379/{number}")
        if timeout is not None:
            monkeypatch.setenv("REDIS_SOCKET_TIMEOUT", timeout)
        engine = getattr(cli, "build")(given)
        assert engine.source is given
        assert isinstance(engine.embedder, getattr(register_engine, "FailFastEmbedder"))
        assert isinstance(getattr(engine.embedder, "embedder"), getattr(gateway, "GatewayEmbedder"))
        assert isinstance(engine.reranker, getattr(gateway, "GatewayReranker"))
        assert isinstance(engine.judge, getattr(gateway, "ChatJudge"))
        assert getattr(engine.store, "client") is client
    assert calls == [("redis://localhost:6379/7", True, 5.0, 5.0), ("redis://localhost:6379/8", True, 2.5, 2.5)]


@pytest.mark.feature("instruction-register-gateway-cli")
def test_cli_reports_degraded_results_and_operation_failures(
    server: GatewayServer, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    given = MemorySource({"rules": [Instruction("old", "old rule")]})
    store = MemoryVectorStore()
    store.put("rules", Instruction("old", "old rule"), (1.0, 0.0))
    engine = Register(
        getattr(gateway, "GatewayEmbedder")(),
        getattr(gateway, "GatewayReranker")(),
        getattr(gateway, "ChatJudge")(),
        store,
        given,
    )
    monkeypatch.setattr(cli, "source", lambda spec: given)
    monkeypatch.setattr(cli, "build", lambda source: engine)
    common = ["--namespace", "rules", "--source", "fixture:make"]
    server.responses["/chat/completions:test-rerank"] = (500, {"error": "test-key"})
    assert getattr(cli, "main")(["register", *common, "--text", "new rule", "--ref", "new"]) == 1
    result = json.loads(capsys.readouterr().out)
    assert result["stored"] is True and result["removed"] == []
    assert result["reason"] == "selection failed"
    assert getattr(cli, "main")(["search", *common, "--text", "query"]) == 1
    assert capsys.readouterr().err == "instructions: operation failed\n"
    server.responses["/embeddings"] = (403, {"error": "test-key"})
    assert getattr(cli, "main")(["reindex", *common]) == 1
    outcomes = json.loads(capsys.readouterr().out)
    assert outcomes == [
        {
            "instruction": {"ref": "old", "text": "old rule"},
            "removed": [],
            "pending": [],
            "stored": False,
            "reason": "embed failed",
            "kept": [],
        }
    ]


@pytest.mark.feature("instruction-register-gateway-cli")
@pytest.mark.parametrize("layer", ["post", "chat"])
def test_cli_search_and_register_answer_empty_on_a_deeply_nested_rerank_reply(
    server: GatewayServer, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], layer: str
) -> None:
    given = MemorySource({"rules": [Instruction("old", "old rule")]})
    store = MemoryVectorStore()
    store.put("rules", Instruction("old", "old rule"), (1.0, 0.0))
    engine = Register(
        getattr(gateway, "GatewayEmbedder")(),
        getattr(gateway, "GatewayReranker")(),
        getattr(gateway, "ChatJudge")(),
        store,
        given,
    )
    monkeypatch.setattr(cli, "source", lambda spec: given)
    monkeypatch.setattr(cli, "build", lambda source: engine)
    common = ["--namespace", "rules", "--source", "fixture:make"]
    deep = "[" * 200000 + "]" * 200000
    body = ('{"choices": ' + deep + "}").encode()
    content = {"choices": [{"message": {"content": deep}}]}
    server.responses["/chat/completions:test-rerank"] = (200, body if layer == "post" else content)
    assert getattr(cli, "main")(["register", *common, "--text", "new rule", "--ref", "new"]) == 0
    assert json.loads(capsys.readouterr().out) == {
        "instruction": {"ref": "new", "text": "new rule"},
        "removed": [],
        "pending": [],
        "stored": True,
        "reason": "",
        "kept": [],
    }
    assert Instruction("old", "old rule") in given.entries("rules")
    assert getattr(cli, "main")(["search", *common, "--text", "query"]) == 0
    assert json.loads(capsys.readouterr().out) == []


@pytest.mark.feature("instruction-register-gateway-cli")
def test_cli_never_serializes_source_or_store_exception_details(
    server: GatewayServer, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    detail = "fake-private-source-detail"
    given = MemorySource({"rules": [Instruction("old ref", "old rule"), Instruction("new", "new rule")]})
    store = MemoryVectorStore()
    store.put("rules", Instruction("old ref", "old rule"), (1.0, 0.0))
    engine = Register(
        getattr(gateway, "GatewayEmbedder")(),
        getattr(gateway, "GatewayReranker")(),
        getattr(gateway, "ChatJudge")(),
        store,
        given,
    )

    def refuse_remove(namespace: str, instruction: Instruction) -> bool:
        raise RuntimeError(detail)

    def refuse_put(namespace: str, instruction: Instruction, vector: tuple[float, ...]) -> None:
        raise RuntimeError(detail)

    monkeypatch.setattr(given, "remove", refuse_remove)
    monkeypatch.setattr(cli, "source", lambda spec: given)
    monkeypatch.setattr(cli, "build", lambda source: engine)
    common = ["--namespace", "rules", "--source", "fixture:make"]
    assert getattr(cli, "main")(["register", *common, "--ref", "new", "--text", "new rule"]) == 1
    captured = capsys.readouterr()
    assert detail not in captured.out + captured.err
    assert json.loads(captured.out) == {
        "instruction": {"ref": "new", "text": "new rule"},
        "removed": [],
        "pending": ["old ref"],
        "stored": False,
        "reason": "source failed",
        "kept": [],
    }
    monkeypatch.setattr(store, "put", refuse_put)
    assert getattr(cli, "main")(["reindex", *common]) == 1
    captured = capsys.readouterr()
    assert detail not in captured.out + captured.err
    assert [item["reason"] for item in json.loads(captured.out)] == ["store failed", "store failed"]
    assert (
        getattr(cli, "output")(Outcome(Instruction("new", "new rule"), reason=detail))["reason"] == "operation failed"
    )


@pytest.mark.parametrize(
    "command,missing",
    [
        ("register", "--namespace"),
        ("register", "--source"),
        ("register", "--text"),
        ("register", "--ref"),
        ("search", "--namespace"),
        ("search", "--source"),
        ("search", "--text"),
        ("reindex", "--namespace"),
        ("reindex", "--source"),
    ],
)
@pytest.mark.feature("instruction-register-gateway-cli")
def test_required_options_are_rejected_individually(
    command: str, missing: str, capsys: pytest.CaptureFixture[str]
) -> None:
    values = {"--namespace": "rules", "--source": "fixture:make"}
    if command != "reindex":
        values["--text"] = "new rule"
    if command == "register":
        values["--ref"] = "new"
    args = [command, *(value for flag, text in values.items() if flag != missing for value in (flag, text))]
    with pytest.raises(SystemExit) as error:
        cli.parser().parse_args(args)
    assert error.value.code == 2
    assert missing in capsys.readouterr().err


@pytest.mark.parametrize("limit", [None, 3])
@pytest.mark.feature("instruction-register-gateway-cli")
def test_search_passes_the_query_and_requested_count(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], limit: int | None
) -> None:
    engine = Mock(spec=Register)
    engine.search.return_value = [Candidate(Instruction("match", "stored rule"), 0.75)]
    given = MemorySource({})
    monkeypatch.setattr(cli, "source", lambda spec: given)
    monkeypatch.setattr(cli, "build", lambda source: engine)
    args = ["search", "--namespace", "rules", "--source", "fixture:make", "--text", "new query"]
    if limit is not None:
        args += ["--limit", str(limit)]
    assert cli.main(args) == 0
    engine.search.assert_called_once_with("rules", "new query", 10 if limit is None else limit)
    assert json.loads(capsys.readouterr().out) == [
        {"instruction": {"ref": "match", "text": "stored rule"}, "score": 0.75}
    ]


@pytest.mark.parametrize("command", ["register", "reindex"])
@pytest.mark.parametrize(
    "stored,pending,reason,expected",
    [(False, (), "", 1), (True, ("old",), "", 1), (True, (), "vector: private detail", 1), (True, (), "", 0)],
)
@pytest.mark.feature("instruction-register-gateway-cli")
def test_exit_status_preserves_each_failure_signal(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    command: str,
    stored: bool,
    pending: tuple[str, ...],
    reason: str,
    expected: int,
) -> None:
    outcome = Outcome(
        Instruction("new", "new rule"),
        pending=pending,
        stored=stored,
        reason=reason,
        failed_stages=("vector",) if reason else (),
    )
    engine = Mock(spec=Register)
    engine.register.return_value = outcome
    engine.reindex.return_value = (outcome,)
    given = MemorySource({})
    monkeypatch.setattr(cli, "source", lambda spec: given)
    monkeypatch.setattr(cli, "build", lambda source: engine)
    args = [command, "--namespace", "rules", "--source", "fixture:make"]
    if command == "register":
        args += ["--text", "new rule", "--ref", "new"]
    assert cli.main(args) == expected
    result = json.loads(capsys.readouterr().out)
    if command == "reindex":
        result = result[0]
    assert result["pending"] == list(pending) and result["stored"] is stored
    assert result["reason"] == ("vector failed" if reason else "")


@pytest.mark.parametrize("stage", ["embed", "checkpoint", "selection", "source", "vector", "store", "unknown"])
@pytest.mark.feature("instruction-register-gateway-cli")
def test_failure_stage_drops_private_details(stage: str) -> None:
    outcome = Outcome(Instruction("new", "new rule"), reason=f"{stage}: private detail", failed_stages=(stage,))
    assert cli.output(outcome)["reason"] == f"{stage if stage != 'unknown' else 'operation'} failed"


@pytest.mark.feature("instruction-register-gateway-cli")
def test_source_loader_exception_is_a_safe_diagnostic() -> None:
    with pytest.raises(cli.SourceError) as error:
        cli.source("missing_instruction_source:make")
    assert (
        str(error.value) == "source module missing_instruction_source cannot be imported by the agentihooks interpreter"
    )
    with pytest.raises(cli.SourceError) as error:
        cli.source("builtins:missing_instruction_factory")
    assert str(error.value) == cli.SOURCE_ERROR


@pytest.mark.feature("instruction-register-gateway-cli")
def test_cli_reports_a_refused_removal_with_its_kept_text(
    server: GatewayServer, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    given = MemorySource({"rules": [Instruction("old", "old rule"), Instruction("new", "new rule")]})
    store = MemoryVectorStore()
    store.put("rules", Instruction("old", "old rule"), (1.0, 0.0))
    engine = Register(
        getattr(gateway, "GatewayEmbedder")(),
        getattr(gateway, "GatewayReranker")(),
        getattr(gateway, "ChatJudge")(),
        store,
        given,
    )

    def keep(namespace: str, instruction: Instruction) -> bool:
        return False

    monkeypatch.setattr(given, "remove", keep)
    monkeypatch.setattr(cli, "source", lambda spec: given)
    monkeypatch.setattr(cli, "build", lambda source: engine)
    args = ["register", "--namespace", "rules", "--source", "fixture:make", "--ref", "new", "--text", "new rule"]
    assert getattr(cli, "main")(args) == 0
    assert json.loads(capsys.readouterr().out) == {
        "instruction": {"ref": "new", "text": "new rule"},
        "removed": [],
        "pending": [],
        "stored": True,
        "reason": "",
        "kept": [{"ref": "old", "text": "old rule"}],
    }
    assert given.entries("rules") == (Instruction("old", "old rule"), Instruction("new", "new rule"))


@pytest.mark.feature("instruction-register-gateway-cli")
def test_cli_succeeds_on_a_restored_text_only_after_its_own_vector_is_written(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.instruction_register.fakes import MemoryEmbedder, MemoryJudge, MemoryReranker

    first = Instruction("rule", "use port 8765")
    update = Instruction("rule", "use port 9000")
    given = MemorySource({"rules": [first]})
    store = MemoryVectorStore()
    embeddings = {first.text: (1.0, 0.0), update.text: (0.0, 1.0)}
    engine = Register(MemoryEmbedder(embeddings), MemoryReranker(), MemoryJudge(), store, given)
    monkeypatch.setattr(cli, "source", lambda spec: given)
    monkeypatch.setattr(cli, "build", lambda source: engine)
    common = ["register", "--namespace", "rules", "--source", "fixture:make", "--ref", "rule", "--text"]
    assert cli.main([*common, first.text]) == 0
    given.instructions["rules"][update.ref] = update
    nearest = store.nearest

    def unavailable(namespace: str, vector: tuple[float, ...], k: int) -> tuple[Candidate, ...]:
        raise RuntimeError("search down")

    monkeypatch.setattr(store, "nearest", unavailable)
    assert cli.main([*common, update.text]) == 1
    monkeypatch.setattr(store, "nearest", nearest)
    given.instructions["rules"][first.ref] = first
    capsys.readouterr()

    assert cli.main([*common, first.text]) == 0

    assert json.loads(capsys.readouterr().out)["stored"] is True
    assert [item.instruction for item in store.nearest("rules", (1.0, 0.0), 10)] == [first]


@pytest.mark.feature("instruction-stage-boundaries")
def test_cli_checkpoint_error_cannot_invent_a_store_failure(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.instruction_register.fakes import MemoryEmbedder, MemoryJudge, MemoryReranker
    from scripts.instruction_register.model import Registration

    instruction = Instruction("new", "new rule")
    given = MemorySource({"rules": [instruction]})
    store = MemoryVectorStore()
    engine = Register(MemoryEmbedder({instruction.text: (1.0, 0.0)}), MemoryReranker(), MemoryJudge(), store, given)
    checkpoint = store.checkpoint

    def fail_completion(namespace: str, registration: Registration) -> None:
        if registration.completed:
            raise RuntimeError("private checkpoint detail; store: private embedded stage")
        checkpoint(namespace, registration)

    monkeypatch.setattr(store, "checkpoint", fail_completion)
    monkeypatch.setattr(cli, "source", lambda spec: given)
    monkeypatch.setattr(cli, "build", lambda source: engine)
    assert (
        cli.main(
            ["register", "--namespace", "rules", "--source", "fixture:make", "--ref", "new", "--text", instruction.text]
        )
        == 1
    )
    captured = capsys.readouterr()
    outcome = json.loads(captured.out)
    assert outcome["stored"] is True
    assert outcome["reason"] == "checkpoint failed"
    assert "private" not in captured.out + captured.err


@pytest.mark.feature("instruction-stage-boundaries")
def test_cli_preserves_actual_selection_and_store_failures(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.instruction_register.fakes import MemoryEmbedder, MemoryJudge, MemoryReranker

    instruction = Instruction("new", "new rule")
    given = MemorySource({"rules": [instruction]})
    store = MemoryVectorStore()
    engine = Register(MemoryEmbedder({instruction.text: (1.0, 0.0)}), MemoryReranker(), MemoryJudge(), store, given)

    def fail_selection(namespace: str, vector: tuple[float, ...], k: int) -> tuple[Candidate, ...]:
        raise RuntimeError("private selection detail; checkpoint: embedded stage")

    def fail_store(namespace: str, incoming: Instruction, vector: tuple[float, ...]) -> None:
        raise RuntimeError("private store detail; embed: embedded stage")

    monkeypatch.setattr(store, "nearest", fail_selection)
    monkeypatch.setattr(store, "put", fail_store)
    monkeypatch.setattr(cli, "source", lambda spec: given)
    monkeypatch.setattr(cli, "build", lambda source: engine)
    assert (
        cli.main(
            ["register", "--namespace", "rules", "--source", "fixture:make", "--ref", "new", "--text", instruction.text]
        )
        == 1
    )
    captured = capsys.readouterr()
    outcome = json.loads(captured.out)
    assert outcome["stored"] is False
    assert outcome["reason"] == "selection failed; store failed"
    assert "private" not in captured.out + captured.err


@pytest.mark.feature("instruction-stage-boundaries")
@pytest.mark.parametrize("completed", [False, True])
def test_cli_replays_structured_checkpoint_stages(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], completed: bool
) -> None:
    from scripts.instruction_register.fakes import MemoryEmbedder, MemoryJudge, MemoryReranker
    from scripts.instruction_register.model import Registration

    instruction = Instruction("new", "new rule")
    given = MemorySource({"rules": [instruction]})
    store = MemoryVectorStore()
    store.checkpoint(
        "rules",
        Registration(
            instruction,
            (1.0, 0.0),
            (),
            completed=completed,
            reason="selection: private; store: embedded stage",
            failed_stages=("selection",),
        ),
    )
    engine = Register(MemoryEmbedder({instruction.text: (1.0, 0.0)}), MemoryReranker(), MemoryJudge(), store, given)
    monkeypatch.setattr(cli, "source", lambda spec: given)
    monkeypatch.setattr(cli, "build", lambda source: engine)
    assert (
        cli.main(
            ["register", "--namespace", "rules", "--source", "fixture:make", "--ref", "new", "--text", instruction.text]
        )
        == 1
    )
    captured = capsys.readouterr()
    outcome = json.loads(captured.out)
    assert outcome["stored"] is True
    assert outcome["reason"] == "selection failed"
    assert "private" not in captured.out + captured.err
