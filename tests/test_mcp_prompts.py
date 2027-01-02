import asyncio
import json
from collections import OrderedDict
from pathlib import Path
from typing import Any

import pytest

from hooks.context import profile_chain
from hooks.mcp import _session
from hooks.mcp._library import LIBRARY, Home
from tests.mcp_homes import caller, reply, skill, text_of, typed, write_home

pytestmark = [pytest.mark.unit, pytest.mark.xdist_group("mcp-sdk"), pytest.mark.feature("mcp-operator-workflows")]


@pytest.fixture(autouse=True)
def network(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_session, "_ENV_FALLBACK_ALLOWED", False)
    monkeypatch.setattr(LIBRARY, "_homes", OrderedDict())
    monkeypatch.setattr(LIBRARY, "_changed", set())
    monkeypatch.setattr(LIBRARY, "_left", {})
    for name in ("ALLOWED_TOOLS", "MCP_CATEGORIES", "AGENTIHOOKS_DOCTRINE_SAMPLER", "AGENTIHOOKS_CALLER_CWD"):
        monkeypatch.delenv(name, raising=False)


def workflow_home(root: Path, label: str = "caller", *, connectors: tuple[str, ...] = ()) -> Path:
    docs = {
        "CI-MANIFESTO#4.1": f"## 4.1 Release\n{label} release doctrine.\n",
        "DELIVERY-REQUIREMENTS-MANIFESTO#0": f"## 0 Delivery\n{label} delivery doctrine.\n",
        "rule/handoffs": f"{label} handoffs rule.",
        "CI-MANIFESTO#12": f"## 12 Handoff\n{label} continuity instructions.\n",
        **{
            f"skill/{name}": skill(name, f"{label} {name} instructions.")
            for name in ("dev-cycle", "audit-ci", "handoff", "init-swarm", "take-master")
        },
    }
    assets = {key: {} for key in docs}
    assets["skill/handoff"] = {"templates/handoff.md": "# Existing handoff template\n"}
    return write_home(root, docs, assets=assets, connectors=connectors)


@pytest.mark.feature("mcp-operator-workflows")
async def test_audit_ci_uses_the_packaged_delivery_manifesto(tmp_path: Path) -> None:
    from hooks.mcp import build_server

    manifesto = Path(__file__).resolve().parents[1] / "profiles/package/manifestos/DELIVERY-REQUIREMENTS-MANIFESTO.md"
    source = f"{manifesto.stem}#0"
    home = write_home(
        tmp_path / "home",
        {source: manifesto.read_text(), "skill/audit-ci": skill("audit-ci", "Audit the delivery gates.")},
        assets={source: {}, "skill/audit-ci": {}},
    )
    async with caller(build_server(["doctrine", "disclosure"]), home) as client:
        assert "audit_ci" in {prompt.name for prompt in await client.list_prompts()}
        result = await client.get_prompt("audit_ci")
        via_tool = await reply(client, "get_prompt", name="audit_ci")
    for text in (prompt_text(result), str(via_tool)):
        assert f"digest of {source}" in text
        assert "How to Use This Document" in text
        assert "skill://audit-ci/SKILL.md" in text


def prompt_text(result: Any) -> str:
    return "\n".join(message.content.text for message in result.messages)


@pytest.mark.parametrize(
    ("name", "needles"),
    [
        (
            "release_dance",
            (
                "caller release doctrine.",
                "digest of CI-MANIFESTO#4.1",
                "skill://dev-cycle/SKILL.md",
                "publish this repository",
            ),
        ),
        (
            "audit_ci",
            (
                "caller delivery doctrine.",
                "digest of DELIVERY-REQUIREMENTS-MANIFESTO#0",
                "caller audit-ci instructions.",
                "skill://audit-ci/SKILL.md",
            ),
        ),
        (
            "handoff",
            (
                "caller handoff instructions.",
                "caller handoffs rule.",
                "digest of rule/handoffs",
                "skill://handoff/SKILL.md",
                "template://handoff/handoff-v2",
                "doctrine://docs/CI-MANIFESTO%2312",
                "- doctrine://assets/skill/handoff/templates/handoff.md",
            ),
        ),
        (
            "init_swarm",
            ("caller init-swarm instructions.", "skill://init-swarm/SKILL.md", "template://ledger/ledger-content"),
        ),
        (
            "take_master",
            ("caller take-master instructions.", "skill://take-master/SKILL.md", "template://ledger/ledger-content"),
        ),
    ],
)
@pytest.mark.feature("mcp-operator-workflows")
async def test_workflows_include_their_required_sources(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, needles: tuple[str, ...]
) -> None:
    from hooks.mcp import build_server

    home = workflow_home(tmp_path / "home")
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "CLAUDE.md").write_text(
        "# Repository\nprivate unrelated text\n## Release dance\npublish this repository\n### Verify\ncheck its version\n## Other\nunrelated trailing text\n"
    )
    monkeypatch.setattr(_session, "caller_folder", lambda: str(repo))
    async with caller(build_server(["doctrine", "disclosure"]), home) as client:
        names = {prompt.name for prompt in await client.list_prompts()}
        result = await client.get_prompt(name, {"request": "current work"})
        via_tool = await reply(client, "get_prompt", name=name, arguments={"request": "current work"})
    text = prompt_text(result)
    assert {"release_dance", "audit_ci", "handoff", "init_swarm", "take_master"} <= names
    assert "Asked for: current work" in text
    assert all(needle in text for needle in needles)
    assert result.messages and all(message.role == "user" for message in result.messages)
    assert name in str(via_tool) or any(needle in str(via_tool) for needle in needles)
    if name == "release_dance":
        assert "check its version" in text
        assert "private unrelated text" not in text and "unrelated trailing text" not in text


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("release_dance", {"skill://dev-cycle/SKILL.md"}),
        ("audit_ci", {"skill://audit-ci/SKILL.md"}),
        ("handoff", {"skill://handoff/SKILL.md", "template://handoff/handoff-v2"}),
        ("init_swarm", {"skill://init-swarm/SKILL.md", "template://ledger/ledger-content"}),
        ("take_master", {"skill://take-master/SKILL.md", "template://ledger/ledger-content"}),
    ],
)
@pytest.mark.feature("mcp-operator-workflows")
async def test_workflow_resource_links_resolve(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, expected: set[str]
) -> None:
    from mcp.types import TextResourceContents

    from hooks.mcp import build_server

    home = workflow_home(tmp_path / "home")
    (home / profile_chain.RENDER_STAMP).write_text(json.dumps({"chain": [profile_chain.PACKAGE_PREFIX + "engineer"]}))
    monkeypatch.setattr(profile_chain, "read_state", lambda: {})
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "CLAUDE.md").write_text("## Release dance\npublish this repository\n")
    monkeypatch.setattr(_session, "caller_folder", lambda: str(repo))
    async with caller(build_server(["doctrine", "disclosure"]), home) as client:
        result = await client.get_prompt(name)
        links = {line for line in prompt_text(result).splitlines() if line.startswith(("skill://", "template://"))}
        assert links == expected
        for uri in links:
            resource = await client.read_resource(uri)
            assert resource and all(isinstance(part, TextResourceContents) and part.text for part in resource)


@pytest.mark.parametrize("name", ["release_dance", "audit_ci", "handoff", "init_swarm", "take_master"])
@pytest.mark.feature("mcp-operator-workflows")
async def test_workflow_arguments_are_validated(tmp_path: Path, name: str) -> None:
    from hooks.mcp import build_server

    async with caller(build_server(["doctrine", "disclosure"]), workflow_home(tmp_path / "home")) as client:
        with pytest.raises(Exception, match="(?i)(argument|extra|unexpected|validation)"):
            await client.get_prompt(name, {"unknown": "value"})
        with pytest.raises(Exception, match="(?i)(4000|length|validation)"):
            await client.get_prompt(name, {"request": "x" * 4001})


SENTENCE = "Render and quote the release procedure only. Do not execute a release"


def release_caller(tmp_path: Path, target: str) -> dict[str, str]:
    (tmp_path / "CLAUDE.md").write_text("## Release dance\npublish this repository\n")
    return {_session.header("PWD"): str(tmp_path), _session.header(_session.TARGET): target}


@pytest.mark.parametrize("name", ["release_dance", "audit_ci", "handoff", "init_swarm", "take_master"])
@pytest.mark.feature("mcp-operator-workflows")
async def test_a_workflow_receives_every_word_claude_code_splits(tmp_path: Path, name: str) -> None:
    from hooks.mcp import build_server

    home = workflow_home(tmp_path / "home")
    async with caller(
        build_server(["doctrine", "disclosure"]), home, sent=release_caller(tmp_path, "claude")
    ) as client:
        split = await typed(client, name, SENTENCE)
        named = prompt_text(await client.get_prompt(name, {"request": SENTENCE}))
        quoted = await typed(client, name, '"two words"  and more')
        long = await typed(client, name, "word " * 500)
        with pytest.raises(Exception, match="4000"):
            await client.get_prompt(name, {"request": "x" * 3999, "word_2": "yz"})
        with pytest.raises(Exception, match="(?i)unexpected"):
            await client.get_prompt(name, {"request": "one", "word_1": "two"})
    assert f"Asked for: {SENTENCE}\n" in split
    assert split == named
    assert "Asked for: two words and more\n" in quoted
    assert "the command line holds the whole request" in long
    assert "the command line holds the whole request" not in split


@pytest.mark.parametrize("name", ["release_dance", "audit_ci", "handoff", "init_swarm", "take_master"])
@pytest.mark.feature("mcp-operator-workflows")
async def test_a_workflow_keeps_one_named_request_for_codex(tmp_path: Path, name: str) -> None:
    from hooks.mcp import build_server

    home = workflow_home(tmp_path / "home")
    sent = {**release_caller(tmp_path, "codex"), _session.header("CODEX_HOME"): str(home)}
    async with caller(build_server(["doctrine", "disclosure"]), home, sent=sent) as client:
        listed = {found.name: [row.name for row in found.arguments or []] for found in await client.list_prompts()}
        native = prompt_text(await client.get_prompt(name, {"request": SENTENCE}))
        by_tool = await reply(client, "get_prompt", name=name, arguments={"request": SENTENCE})
    assert listed[name] == ["request"]
    assert f"Asked for: {SENTENCE}\n" in native
    assert [message["content"] for message in by_tool["messages"]] == [native]


@pytest.mark.feature("mcp-operator-workflows")
async def test_workflows_keep_callers_separate(tmp_path: Path) -> None:
    from hooks.mcp import build_server

    server = build_server(["doctrine", "disclosure"])
    first = workflow_home(tmp_path / "first", "first")
    second = workflow_home(tmp_path / "second", "second")
    async with caller(server, first) as one, caller(server, second) as two:
        results = await asyncio.gather(one.get_prompt("audit_ci"), two.get_prompt("audit_ci"))
    assert "first delivery doctrine." in prompt_text(results[0]) and "second" not in prompt_text(results[0])
    assert "second delivery doctrine." in prompt_text(results[1]) and "first" not in prompt_text(results[1])


@pytest.mark.parametrize("inherited_folder", [None, "stale"])
@pytest.mark.feature("mcp-operator-workflows")
async def test_release_uses_the_header_helpers_actual_working_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, inherited_folder: str | None
) -> None:
    from hooks.mcp import build_server
    from hooks.mcp.__main__ import caller_headers
    from scripts import local_secret

    home = workflow_home(tmp_path / "home")
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "CLAUDE.md").write_text("# Repository\n## Release dance\npublish caller repository\n")
    stale = tmp_path / "stale"
    stale.mkdir()
    (stale / "CLAUDE.md").write_text("# Another repository\n")
    monkeypatch.chdir(repo)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home))
    if inherited_folder is None:
        monkeypatch.delenv("PWD", raising=False)
    else:
        monkeypatch.setenv("PWD", str(stale))
    monkeypatch.setattr(local_secret, "carried", lambda port: {})
    headers = caller_headers()
    async with caller(build_server(["doctrine", "disclosure"]), home, sent=headers) as client:
        result = await client.get_prompt("release_dance")
    assert "publish caller repository" in prompt_text(result)
    assert headers[_session.header("PWD")] == str(repo)
    assert headers["x-agentihooks-helper-pwd"] == str(repo)


@pytest.mark.parametrize("operation", ["prompt", "get_prompt", "project_rules_read"])
@pytest.mark.feature("mcp-operator-workflows")
async def test_slot_helper_keeps_the_launch_repository_after_changing_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, operation: str
) -> None:
    import os
    import subprocess
    import sys

    from hooks.mcp import build_server
    from scripts.routing import claude_ai

    home = workflow_home(tmp_path / "profile", connectors=("project-rules",))
    (home / "CLAUDE.md").write_text("# Profile without repository release instructions\n")
    repo = tmp_path / "repository"
    rules = repo / ".claude" / "rules"
    rules.mkdir(parents=True)
    (rules / "workflow.md").write_text("Use this repository's workflow.\n")
    (repo / "CLAUDE.md").write_text("# Repository\n## Release dance\npublish caller repository\n")
    slot = tmp_path / "slot"
    monkeypatch.chdir(repo)
    monkeypatch.setattr(claude_ai.login, "numbers", lambda: [1])
    monkeypatch.setattr(claude_ai.login, "home", lambda number: slot)
    monkeypatch.setattr(claude_ai, "_home", lambda environ, number: home)
    child = claude_ai.session(
        {
            "HOME": str(tmp_path),
            "AGENTIHOOKS_HOME": str(tmp_path),
            "PATH": os.defpath,
            "PYTHONPATH": str(Path(__file__).resolve().parents[1]),
            "PWD": str(home),
            "AGENTIHOOKS_CALLER_CWD": str(home),
        },
        slot,
        home.name,
    )
    child["PWD"] = str(home)
    done = subprocess.run(
        [sys.executable, "-m", "hooks.mcp", "--headers"],
        cwd=home,
        env=child,
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    headers = json.loads(done.stdout)
    async with caller(build_server(["doctrine", "disclosure", "connectors"]), home, sent=headers) as client:
        if operation == "prompt":
            assert "publish caller repository" in prompt_text(await client.get_prompt("release_dance"))
        elif operation == "project_rules_read":
            result = await client.call_tool(operation)
            listed = next(
                json.loads(text) for row in result.content if (text := getattr(row, "text", "")).startswith("{")
            )
            assert listed == {"success": True, "rules": ["workflow.md"]}
            assert (await reply(client, operation, name="workflow.md"))["text"] == "Use this repository's workflow.\n"
        else:
            assert "publish caller repository" in str(await client.call_tool(operation, {"name": "release_dance"}))
    assert headers[_session.header("PWD")] == str(repo)
    assert headers["x-agentihooks-helper-pwd"] == str(home)


@pytest.mark.feature("mcp-operator-workflows")
async def test_release_reads_the_session_repository_when_the_helper_runs_in_the_configuration_folder(
    tmp_path: Path,
) -> None:
    import os
    import subprocess
    import sys

    from hooks.mcp import build_server

    home = workflow_home(tmp_path / "profile")
    (home / "CLAUDE.md").write_text("# Profile without repository release instructions\n")
    repo = tmp_path / "repository"
    repo.mkdir()
    (repo / "CLAUDE.md").write_text("# Repository\n## Release dance\npublish caller repository\n")
    harness = "import subprocess, sys; subprocess.run(sys.argv[2:], cwd=sys.argv[1], check=True)"
    done = subprocess.run(
        [sys.executable, "-c", harness, str(home), sys.executable, "-m", "hooks.mcp", "--headers"],
        cwd=repo,
        env={
            "HOME": str(tmp_path),
            "AGENTIHOOKS_HOME": str(tmp_path),
            "PATH": os.defpath,
            "PYTHONPATH": str(Path(__file__).resolve().parents[1]),
            "CLAUDE_CONFIG_DIR": str(home),
        },
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    headers = json.loads(done.stdout)
    async with caller(build_server(["doctrine", "disclosure"]), home, sent=headers) as client:
        assert "publish caller repository" in prompt_text(await client.get_prompt("release_dance"))
    assert headers["x-agentihooks-helper-pwd"] == str(home)


@pytest.mark.parametrize("directory", [None, "${PWD:-}"])
@pytest.mark.feature("mcp-operator-workflows")
async def test_release_without_a_caller_directory_reports_the_missing_context(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, directory: str | None
) -> None:
    from hooks.mcp import build_server

    home = workflow_home(tmp_path / "home")
    (tmp_path / "CLAUDE.md").write_text("## Release dance\nnever use the server repository\n")
    monkeypatch.chdir(tmp_path)
    sent = {_session.header("PWD"): directory} if directory is not None else {}
    async with caller(build_server(["doctrine", "disclosure"]), home, sent=sent) as client:
        with pytest.raises(Exception, match="cannot tell which folder the caller works in"):
            await client.get_prompt("release_dance")


@pytest.mark.feature("mcp-operator-workflows")
async def test_release_requires_repository_release_instructions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from hooks.mcp import build_server

    monkeypatch.setattr(_session, "caller_folder", lambda: str(tmp_path))
    async with caller(build_server(["doctrine", "disclosure"]), workflow_home(tmp_path / "home")) as client:
        assert "release_dance" in {prompt.name for prompt in await client.list_prompts()}
        with pytest.raises(Exception, match="(?i)(release|CLAUDE)"):
            await client.get_prompt("release_dance")


@pytest.mark.parametrize("has_file", [False, True])
@pytest.mark.parametrize("helper_directory", [None, "same", "different"])
@pytest.mark.feature("mcp-operator-workflows")
async def test_release_error_identifies_the_read_file_and_directory_source(
    tmp_path: Path, has_file: bool, helper_directory: str | None
) -> None:
    from hooks.mcp import build_server

    repo = tmp_path / "repository"
    repo.mkdir()
    file = repo / "CLAUDE.md"
    if has_file:
        file.write_text("# Repository without release instructions\n")
    sent = {_session.header("PWD"): str(repo)}
    helper = repo if helper_directory == "same" else tmp_path / "helper repository"
    if helper_directory is not None:
        sent["x-agentihooks-helper-pwd"] = str(helper)
    async with caller(build_server(["doctrine", "disclosure"]), workflow_home(tmp_path / "home"), sent=sent) as client:
        with pytest.raises(Exception) as caught:
            await client.get_prompt("release_dance")
        via_tool = await text_of(client, "get_prompt", name="release_dance")
    for error in (str(caught.value), str(via_tool)):
        assert str(file) in error
        assert "source=request header x-agentihooks-pwd" in error
        if helper_directory is None:
            assert "headers helper cwd=not carried" in error
        else:
            assert f"headers helper cwd={str(helper)!r}" in error


@pytest.mark.feature("mcp-operator-workflows")
async def test_release_error_identifies_the_dedicated_process_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fastmcp.exceptions import PromptError

    from hooks.mcp import prompts
    from hooks.mcp.prompts.release_dance import release_dance

    home = LIBRARY.home(workflow_home(tmp_path / "home"))

    async def current_home() -> Home:
        return home

    monkeypatch.setattr(prompts, "caller_home", current_home)
    monkeypatch.setattr(_session, "_ENV_FALLBACK_ALLOWED", True)
    monkeypatch.chdir(tmp_path)
    (tmp_path / "CLAUDE.md").write_text("# No release section\n")
    with pytest.raises(PromptError) as caught:
        await release_dance()
    error = str(caught.value)
    assert str(tmp_path / "CLAUDE.md") in error
    assert "source=dedicated server process cwd" in error
    assert "x-agentihooks-pwd" not in error


@pytest.mark.feature("mcp-operator-workflows")
async def test_workflow_builders_return_prompt_results(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from fastmcp.exceptions import PromptError
    from fastmcp.prompts import PromptResult

    from hooks.mcp import prompts
    from hooks.mcp.prompts.audit_ci import audit_ci
    from hooks.mcp.prompts.handoff import handoff
    from hooks.mcp.prompts.init_swarm import init_swarm
    from hooks.mcp.prompts.release_dance import release_dance
    from hooks.mcp.prompts.take_master import take_master

    home = LIBRARY.home(workflow_home(tmp_path / "home"))

    async def current_home() -> Home:
        return home

    monkeypatch.setattr(prompts, "caller_home", current_home)
    monkeypatch.setattr(_session, "caller_folder", lambda: str(tmp_path))
    (tmp_path / "CLAUDE.md").write_text("## Release dance\npublish this repository\n")
    for builder in (release_dance, audit_ci, handoff, init_swarm, take_master):
        result = await builder("current work")
        assert isinstance(result, PromptResult)
        assert "Asked for: current work" in prompt_text(result)
    long_home = LIBRARY.home(
        write_home(tmp_path / "long", {"skill/handoff": "x" * 70_000, "rule/handoffs": "Keep continuity."})
    )
    long = await prompts.compose("handoff", long_home, "")
    assert "[cut at character 60000 of 70000: read on with offset=60000]" in prompt_text(long)
    with pytest.raises(PromptError, match="(?i)(missing|not found|unknown)"):
        await prompts.compose("audit_ci", LIBRARY.home(write_home(tmp_path / "empty", {})), "")
