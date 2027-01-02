"""An enforcement that names a doctrine section is delivered as the digest and the read command of that section."""

from __future__ import annotations

import json
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from hooks.context import enforcement, injection_trace
from tests.mcp_doubles import sync_tool

pytestmark = [pytest.mark.unit, pytest.mark.xdist_group("mcp-sdk")]

SECTION = "CI-MANIFESTO#2.1"
DIGEST = "Fix in a worktree."


def _home(root: Path, digest: str = DIGEST) -> Path:
    sections = {SECTION: {"digest": digest, "triggers": [], "enforcements": [], "assets": {}}}
    (root / "doctrine").mkdir(parents=True, exist_ok=True)
    (root / "doctrine" / "index.json").write_text(json.dumps({"docs": [], "sidecar": {"sections": sections}}))
    return root


@pytest.fixture(autouse=True)
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for name in ("store", "delivery"):
        monkeypatch.setattr(enforcement, f"_{name}_path", lambda name=name: tmp_path / f"{name}.json")
    monkeypatch.setattr(enforcement, "_get_bundle_path", lambda: None)
    monkeypatch.setattr(enforcement, "_get_active_profile", lambda: None)
    root = _home(tmp_path / "home")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(root))
    return root


def _stored(tmp_path: Path) -> list[dict[str, Any]]:
    path = tmp_path / "store.json"
    return json.loads(path.read_text())["enforcements"] if path.exists() else []


def _cli(monkeypatch: pytest.MonkeyPatch, *args: str) -> None:
    from scripts import install

    monkeypatch.setattr(sys, "argv", ["agentihooks", "enforcement", *args])
    install.main()


def _set(matcher: str | None = None) -> str:
    made = enforcement.add_enforcement("", 5, matcher=matcher, enforcement_type="section", path=SECTION)
    assert made is not None
    return made


@pytest.mark.feature("enforcement-doctrine-section")
def test_a_section_is_told_as_its_digest_and_its_read_command_and_again_after_a_compaction(home: Path) -> None:
    made = _set()
    told = enforcement.get_session_start_enforcements("s1")
    assert told is not None
    assert made in told and f"{SECTION}: {DIGEST}" in told
    assert "read resource doctrine://ci/2.1" in told
    assert "agentihooks doctrine" not in told
    assert enforcement.get_session_start_enforcements("s1") is None
    enforcement.reset_session_delivery("s1")
    assert enforcement.get_session_start_enforcements("s1") == told


@pytest.mark.feature("enforcement-doctrine-section")
def test_a_matched_section_is_claimed_by_the_banner_that_went_out() -> None:
    _set("bash.kubectl")
    payload = {"tool_input": {"command": "kubectl get pods"}, "cwd": ""}
    [(_, banner)] = enforcement.pretool_blocks(payload, "s1", "Bash")
    assert "Type: section" in banner and DIGEST in banner
    enforcement.claim_told(payload, "s1", "Bash", banner)
    assert enforcement.pretool_blocks(payload, "s1", "Bash") == []


@pytest.mark.feature("enforcement-doctrine-section")
def test_the_digest_told_is_the_one_the_home_holds_now(home: Path) -> None:
    _set()
    _home(home, "Fix it on dev.")
    assert "Fix it on dev." in (enforcement.get_session_start_enforcements("s1") or "")


@pytest.mark.feature("enforcement-doctrine-section")
def test_a_home_that_lost_the_section_says_so_instead_of_going_silent(home: Path) -> None:
    _set()
    (home / "doctrine" / "index.json").unlink()
    assert f"SECTION UNAVAILABLE: no digest for {SECTION}" in (enforcement.get_session_start_enforcements("s1") or "")


@pytest.mark.feature("enforcement-section-own-text")
@pytest.mark.parametrize("told_by", [enforcement.format_enforcement_banner, enforcement.format_enforcement_digest])
def test_a_home_without_the_section_is_told_the_text_of_the_entry(home: Path, told_by: Callable[[Any], str]) -> None:
    entry = {"id": "e1", "type": "section", "section": SECTION, "message": "Never live patch."}
    given = entry if told_by is enforcement.format_enforcement_banner else [entry]
    assert DIGEST in told_by(given) and "Never live patch." not in told_by(given)
    (home / "doctrine" / "index.json").unlink()
    assert "Never live patch." in told_by(given) and "SECTION UNAVAILABLE" not in told_by(given)


@pytest.mark.feature("enforcement-doctrine-section")
def test_the_trace_names_the_section(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("hooks.config.AGENTIHOOKS_HOME", tmp_path)
    _set()
    enforcement.get_session_start_enforcements("s1")
    assert [row["text"] for row in injection_trace.trace("s1")] == [SECTION]


def _tell_at_start(entry: dict[str, Any]) -> None:
    enforcement.get_session_start_enforcements("s1")


def _tell_on_a_tool_call(entry: dict[str, Any]) -> None:
    enforcement.claim_told({"cwd": ""}, "s1", "Bash", enforcement.format_enforcement_banner(entry))


@pytest.mark.feature("told-record-names-section")
@pytest.mark.parametrize("tell", [_tell_at_start, _tell_on_a_tool_call])
@pytest.mark.parametrize(
    ("digest", "own", "field"),
    [
        (DIGEST, {"message": "Never live patch."}, "section_digest"),
        ("", {"message": "Never live patch."}, "section_short_text"),
        ("", {}, "section_unavailable"),
    ],
)
def test_the_record_names_the_section_and_which_text_was_told(
    digest: str,
    own: dict[str, str],
    field: str,
    tell: Callable[[dict[str, Any]], None],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("hooks.config.AGENTIHOOKS_HOME", tmp_path)
    _home(tmp_path / "home", digest)
    entry = {"id": "e1", "type": "section", "section": SECTION, "ends_at": "2999-01-01T00:00:00Z", **own}
    (tmp_path / "store.json").write_text(json.dumps({"enforcements": [entry]}))
    tell(entry)
    tell(entry)
    [row] = injection_trace.trace("s1")
    assert row["locator"] == {"store": str(tmp_path / "store.json"), "id": "e1", field: SECTION}
    assert row["text"] == own.get("message", SECTION) and DIGEST not in json.dumps(row)


@pytest.mark.feature("enforcement-doctrine-section")
def test_the_command_stores_and_lists_a_section(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _cli(monkeypatch, "set", "--type", "section", "--section", SECTION)
    [entry] = _stored(tmp_path)
    assert (entry["type"], entry["section"]) == ("section", SECTION) and "message" not in entry
    _cli(monkeypatch, "list")
    assert f"Section: {SECTION}" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("args", "reason"),
    [
        (["--type", "section", "--section", "CI-MANIFESTO#99"], "no digest for CI-MANIFESTO#99"),
        (["--type", "section"], "--section is required for type=section"),
        (["--section", SECTION, "a message"], "--section requires --type section"),
        (["--type", "section", "--section", SECTION, "a message"], "not a message"),
    ],
)
@pytest.mark.feature("enforcement-doctrine-section")
def test_the_command_refuses_a_missing_section_and_stores_nothing(
    args: list[str],
    reason: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit) as refused:
        _cli(monkeypatch, "set", *args)
    assert refused.value.code == 1 and reason in capsys.readouterr().err
    assert _stored(tmp_path) == []


@pytest.mark.feature("enforcement-doctrine-section")
def test_a_section_without_a_digest_is_refused(home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _home(home, "")
    with pytest.raises(SystemExit):
        _cli(monkeypatch, "set", "--type", "section", "--section", SECTION)
    assert _stored(tmp_path) == []


@pytest.mark.feature("enforcement-doctrine-section")
@pytest.mark.parametrize("named", [None, ""])
def test_a_section_enforcement_that_names_no_section_is_not_stored(tmp_path: Path, named: str | None) -> None:
    assert enforcement.add_enforcement("read this", 5, enforcement_type="section", path=named) is None
    assert _stored(tmp_path) == []


@pytest.fixture
def tool(monkeypatch: pytest.MonkeyPatch, home: Path) -> Any:
    from hooks.mcp import _library
    from hooks.mcp import enforcement as category

    monkeypatch.setattr(_library, "caller_root", lambda: home)
    kept: dict[str, Any] = {}

    class Server:
        def tool(self, function: Any = None, **_options: object) -> Any:
            def keep(fn: Any) -> Any:
                kept[fn.__name__] = sync_tool(fn)
                return fn

            return keep(function) if function is not None else keep

    category.register(Server())
    return kept["enforcement_set"]


@pytest.mark.feature("enforcement-doctrine-section")
def test_the_tool_reads_the_section_from_the_home_of_the_caller(
    tool: Any, home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "server"))
    reply = json.loads(tool(type="section", path=SECTION))
    assert reply["success"] is True and reply["path"] == SECTION
    assert [entry["section"] for entry in _stored(tmp_path)] == [SECTION]


@pytest.mark.parametrize("named", ["", "CI-MANIFESTO#99"])
@pytest.mark.feature("enforcement-doctrine-section")
def test_the_tool_refuses_a_missing_section(tool: Any, named: str, tmp_path: Path) -> None:
    reply = json.loads(tool(type="section", path=named))
    assert reply["success"] is False and f"no digest for {named}" in reply["error"]
    assert _stored(tmp_path) == []


@pytest.mark.feature("enforcement-doctrine-section")
def test_the_tool_refuses_a_caller_without_a_home(tool: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("hooks.mcp._library.caller_root", lambda: None)
    assert json.loads(tool(type="section", path=SECTION))["success"] is False
    assert _stored(tmp_path) == []
