import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.inbox.seats import SeatMemory, SwarmCulture
from scripts.instruction_register import swarm as registers
from scripts.instruction_register.cli import output as instruction_output
from scripts.instruction_register.engine import Register
from scripts.instruction_register.fakes import MemoryEmbedder, MemoryJudge, MemoryReranker
from scripts.instruction_register.model import Instruction, Outcome
from scripts.instruction_register.ports import Embedder, Source
from scripts.instruction_register.redis_store import RedisVectorStore
from scripts.instruction_register.swarm import build as build_register
from scripts.swarm import cli, instruction_cli, learned_cli
from scripts.swarm.cli_parser import build_parser

MASTER = ("probe", "--as", "master@probe")


@pytest.mark.feature("swarm-instruction-register-stores")
def test_culture_add_accepts_one_instruction_line() -> None:
    args = build_parser().parse_args(["probe", "culture", "add", "use current guidance"])
    assert (args.command, args.action, args.text) == ("culture", "add", "use current guidance")


@pytest.mark.feature("swarm-instruction-register-stores")
def test_swarm_reindex_has_an_explicit_handler() -> None:
    args: Any = build_parser().parse_args(["probe", "reindex"])
    assert args.command == "reindex"
    assert args.handler is cli.cmd_reindex


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> Any:
    from fakeredis import FakeRedis

    client = FakeRedis(decode_responses=True)

    def build(client: Any, source: Source, embedder: Embedder | None = None) -> Register:
        embeddings = {entry.text: (1.0, 0.0) for entry in source.entries("")}
        return Register(MemoryEmbedder(embeddings), MemoryReranker(), MemoryJudge(), RedisVectorStore(client), source)

    def config(slug: str) -> None:
        assert slug == "probe"

    def agents(slug: str) -> list[Any]:
        assert slug == "probe"
        return [SimpleNamespace(name="master@probe", lane=cli.MASTER)]

    monkeypatch.setattr(registers, "build", build)
    return SimpleNamespace(memory=SeatMemory(client), culture=SwarmCulture(client), config=config, agents=agents)


@pytest.mark.feature("swarm-instruction-register-stores")
def test_reindex_command_indexes_current_culture_and_only_active_notes(
    store: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    store.memory.learn("eng-1@probe", "engineer", "current because needed", 10)
    store.memory.learn("eng-1@probe", "engineer", "retired because outdated", 11)
    store.memory.retire("eng-1@probe", 2, "master", "because outdated", 20)
    store.culture.set("probe", "# Culture\n\n- current guidance\n", by="operator")
    args: Any = build_parser().parse_args(["probe", "--as", "master@probe", "reindex"])
    args.handler(store, args)
    assert json.loads(capsys.readouterr().out) == {"swarm": "probe", "indexed": 2, "failed": []}


@pytest.mark.feature("swarm-instruction-register-stores")
def test_culture_add_dispatch_preserves_quarantine_and_prints_the_new_text(
    store: Any, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    args = build_parser().parse_args([*MASTER, "culture", "add", "current guidance"])
    cli.cmd_culture(store, args)
    assert capsys.readouterr().out == "- current guidance\n"
    seen: list[str] = []

    def refuse(text: str) -> str:
        seen.append(text)
        return "withheld instruction"

    monkeypatch.setattr(cli.quarantine, "patch_refusal", refuse)
    with pytest.raises(cli.SwarmError, match="withheld instruction"):
        cli.cmd_culture(store, args)
    assert store.culture.get("probe") == "- current guidance\n"
    assert seen == ["current guidance"]


@pytest.mark.feature("swarm-instruction-register-stores")
def test_culture_set_and_show_preserve_file_text(
    store: Any, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "culture.md"
    text = "# Culture\n\n- keep guidance\n"
    path.write_text(text)
    cli.cmd_culture(store, build_parser().parse_args([*MASTER, "culture", "set", str(path)]))
    assert json.loads(capsys.readouterr().out) == {"swarm": "probe", "culture": "set", "failed": []}
    cli.cmd_culture(store, build_parser().parse_args(["probe", "culture", "show"]))
    assert capsys.readouterr().out == text


@pytest.mark.feature("swarm-instruction-register-stores")
def test_culture_set_refuses_quarantined_text_before_replacing_it(
    store: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store.culture.set("probe", "- retained\n", by="operator")
    path = tmp_path / "culture.md"
    path.write_text("- withheld\n")
    monkeypatch.setattr(cli.quarantine, "patch_refusal", lambda text: "withheld instruction")
    with pytest.raises(cli.SwarmError, match="withheld instruction"):
        cli.cmd_culture(store, build_parser().parse_args([*MASTER, "culture", "set", str(path)]))
    assert store.culture.get("probe") == "- retained\n"


@pytest.mark.feature("swarm-instruction-register-stores")
def test_culture_set_reports_an_unreadable_file(store: Any, tmp_path: Path) -> None:
    with pytest.raises(cli.SwarmError, match="cannot read the culture file"):
        cli.cmd_culture(store, build_parser().parse_args([*MASTER, "culture", "set", str(tmp_path / "missing")]))


@pytest.mark.feature("swarm-instruction-register-stores")
def test_empty_culture_show_keeps_the_existing_refusal_message(store: Any, capsys: pytest.CaptureFixture[str]) -> None:
    cli.cmd_culture(store, build_parser().parse_args(["probe", "culture", "show"]))
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == "swarm probe has no culture yet; write one with culture set FILE\n"


@pytest.mark.parametrize("text", ["", "# heading", "one\ntwo", "one\n"])
@pytest.mark.feature("swarm-instruction-register-stores")
def test_culture_add_refuses_every_non_instruction_line(store: Any, text: str) -> None:
    with pytest.raises(cli.SwarmError, match="culture add needs one instruction line"):
        cli.cmd_culture(store, build_parser().parse_args([*MASTER, "culture", "add", text]))
    assert store.culture.get("probe") == ""


@pytest.mark.feature("swarm-instruction-register-stores")
def test_master_prompt_and_command_references_advertise_culture_registration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from pathlib import Path

    from scripts.swarm import prompt

    monkeypatch.setattr(prompt, "summary_lines", lambda slug: [])
    master = prompt.build_master("probe", "/repo", "master", {})
    command = "agentihooks swarm probe --as master"
    assert (
        f"- Keep the swarm culture current: {command} culture add TEXT registers one new line and retires superseded guidance. "
        f"{command} culture show prints it; {command} culture set FILE replaces and reindexes the whole text. "
        f"Use {command} reindex for existing notes and culture. Every new occupant of every seat reads it."
    ) in master.splitlines()
    reference = (
        Path(__file__).resolve().parents[2] / "profiles/package/skills/agentihooks-toolbelt/SKILL.md"
    ).read_text()
    for text in (master, cli.__doc__ or "", reference):
        assert "culture add TEXT" in text
        assert "culture set FILE" in text
        assert "reindex" in text
    rule = (Path(__file__).resolve().parents[2] / "profiles/package/rules/instructions-register-engine.md").read_text()
    assert "swarm <slug> learned" in rule
    assert "swarm <slug> culture add" in rule


@pytest.mark.feature("swarm-instruction-register-stores")
def test_reindex_refuses_an_engineer_before_touching_vectors(store: Any, capsys: pytest.CaptureFixture[str]) -> None:
    vectors = RedisVectorStore(store.culture.redis)
    instruction = Instruction("orphan", "retained until authorized maintenance")
    vectors.put("swarm:probe:culture", instruction, (1.0, 0.0))
    args = build_parser().parse_args(["probe", "--as", "engineer@probe", "reindex"])
    with pytest.raises(cli.SwarmError, match="^reindex requires the master or operator$"):
        args.handler(store, args)
    assert capsys.readouterr().out == ""
    assert [item.instruction for item in vectors.nearest("swarm:probe:culture", (1.0, 0.0), 10)] == [instruction]


@pytest.mark.feature("swarm-instruction-register-stores")
def test_reindex_helper_reports_gateway_failure_and_retains_source(
    store: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    store.culture.set("probe", "- retained guidance\n", by="operator")

    def refuse(client: Any, source: Source, embedder: Embedder | None = None) -> Register:
        raise ValueError("instruction gateway is not configured")

    monkeypatch.setattr(registers, "build", refuse)
    instruction_cli.reindex(store, build_parser().parse_args(["probe", "reindex"]))
    line = Instruction(hashlib.sha256(b"- retained guidance").hexdigest(), "- retained guidance")
    assert json.loads(capsys.readouterr().out) == {
        "swarm": "probe",
        "indexed": 0,
        "failed": [{"ref": line.ref, "text": line.text, "reason": "instruction gateway is not configured"}],
    }
    assert store.culture.get("probe") == "- retained guidance\n"


@pytest.fixture(
    params=[
        ("http://gateway.proof.svc:4000/v1", "instruction gateway is not configured"),
        ("http://gateway.proof.svc:raw-gateway-port/v1", "configuration failed"),
    ],
    ids=["missing", "invalid-port"],
)
def gateway_configuration_failure(request: pytest.FixtureRequest, store: Any, monkeypatch: pytest.MonkeyPatch) -> str:
    url, reason = request.param
    monkeypatch.setattr(registers, "build", build_register)
    monkeypatch.delenv("AGENTIHOOKS_INSTRUCTION_REGISTER_KEY", raising=False)
    monkeypatch.setenv("AGENTIHOOKS_INSTRUCTION_REGISTER_URL", url)
    monkeypatch.setenv("AGENTIHOOKS_INSTRUCTION_REGISTER_EMBED_DIMENSION", "256")
    monkeypatch.setenv("AGENTIHOOKS_INSTRUCTION_REGISTER_RELEVANCE_FLOOR", "0.5")
    return reason


@pytest.mark.feature("swarm-instruction-register-stores")
def test_culture_set_reports_safe_gateway_configuration(
    store: Any,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    gateway_configuration_failure: str,
) -> None:
    path = tmp_path / "culture.md"
    lines = ["- first guidance", "- second guidance"]
    text = "# Culture\n\n" + "\n".join(lines) + "\n"
    path.write_text(text)
    cli.cmd_culture(store, build_parser().parse_args([*MASTER, "culture", "set", str(path)]))
    assert json.loads(capsys.readouterr().out) == {
        "swarm": "probe",
        "culture": "set",
        "failed": [
            {"ref": hashlib.sha256(line.encode()).hexdigest(), "text": line, "reason": gateway_configuration_failure}
            for line in lines
        ],
    }
    assert store.culture.get("probe") == text


@pytest.mark.feature("swarm-instruction-register-stores")
def test_reindex_reports_safe_gateway_configuration(
    store: Any,
    capsys: pytest.CaptureFixture[str],
    gateway_configuration_failure: str,
) -> None:
    store.memory.learn("eng-1@probe", "engineer", "current because needed", 10)
    store.memory.learn("eng-1@probe", "engineer", "retired because outdated", 11)
    store.memory.retire("eng-1@probe", 2, "master", "because outdated", 20)
    text = "# Culture\n\n- retained guidance\n"
    store.culture.set("probe", text, by="operator")
    before = store.memory.learned("eng-1@probe")
    args: Any = build_parser().parse_args(["probe", "--as", "master@probe", "reindex"])
    args.handler(store, args)
    assert json.loads(capsys.readouterr().out) == {
        "swarm": "probe",
        "indexed": 0,
        "failed": [
            {
                "ref": hashlib.sha256(b"- retained guidance").hexdigest(),
                "text": "- retained guidance",
                "reason": gateway_configuration_failure,
            },
            {"ref": "1", "text": "current because needed", "reason": gateway_configuration_failure},
        ],
    }
    assert store.culture.get("probe") == text
    assert store.memory.learned("eng-1@probe") == before


@pytest.mark.feature("swarm-instruction-register-stores")
@pytest.mark.parametrize("command", ["culture", "learned"])
@pytest.mark.parametrize(
    ("reason", "failed_stages", "safe"),
    [
        ("embed: fake-private-detail", ("embed",), "embed failed"),
        ("embed: fake-private-detail from store", ("embed",), "embed failed"),
        ("checkpoint: fake-private-detail", ("checkpoint",), "checkpoint failed"),
        ("checkpoint: fake-private-detail; store: fake-private-detail", ("checkpoint",), "checkpoint failed"),
        ("selection: fake-private-detail", ("selection",), "selection failed"),
        (
            "selection: fake-private-detail; store: fake-private-detail",
            ("selection", "store"),
            "selection failed; store failed",
        ),
        ("source old ref: fake-private-detail; removal unconfirmed", ("source",), "source failed"),
        ("vector old ref: fake-private-detail", ("vector",), "vector failed"),
        ("store: fake-private-detail", ("store",), "store failed"),
        ("unrecognized: fake-private-detail", (), "operation failed"),
        ("store: fake-private-detail", (), "operation failed"),
        ("instruction gateway is not configured", (), "instruction gateway is not configured"),
        ("configuration failed", (), "configuration failed"),
        ("", (), ""),
    ],
)
def test_swarm_instruction_diagnostics_exclude_private_exception_details(
    store: Any,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    command: str,
    reason: str,
    failed_stages: tuple[str, ...],
    safe: str,
) -> None:
    def refuse(self: Register, namespace: str, text: str, ref: str) -> Outcome:
        return Outcome(Instruction(ref, text), reason=reason, failed_stages=failed_stages)

    monkeypatch.setattr(Register, "register", refuse)
    text = "current because needed"
    if command == "culture":
        cli.cmd_culture(store, build_parser().parse_args([*MASTER, "culture", "add", text]))
        captured = capsys.readouterr()
        assert "fake-private-detail" not in captured.out + captured.err
        assert captured.out == f"- {text}\n"
        assert json.loads(captured.err) == {
            "swarm": "probe",
            "culture": "add",
            "failed": [{"ref": hashlib.sha256(f"- {text}".encode()).hexdigest(), "text": f"- {text}", "reason": safe}],
        }
        assert store.culture.get("probe") == f"- {text}\n"
    else:
        args = build_parser().parse_args(["probe", "learned", text])
        learned_cli.learn(store, "eng-1@probe", "engineer", args, 10)
        captured = capsys.readouterr()
        assert "fake-private-detail" not in captured.out + captured.err
        assert captured.err == ""
        assert json.loads(captured.out) == {
            "seat": "eng-1@probe",
            "learned": text,
            "maturity": "note",
            "failed": [{"ref": "1", "text": text, "reason": safe}],
        }
        assert store.memory.learned("eng-1@probe")[0]["text"] == text
    assert (
        instruction_output(Outcome(Instruction("incoming", text), reason=reason, failed_stages=failed_stages))["reason"]
        == safe
    )
