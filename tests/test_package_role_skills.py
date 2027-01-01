import json
import re
import shlex
from pathlib import Path

import pytest
import yaml

from scripts.claude_login import _parser as claude_login_parser
from scripts.forge.cli import parse as forge_parse
from scripts.inbox.cli import build_parser as msg_parser
from scripts.review.cli import parser as review_parser
from scripts.seat_brief import build_parser as seat_parser
from scripts.swarm.cli import build_parser as swarm_parser
from scripts.swarm_ledger.ledger import build_parser as ledger_parser
from tests.skill_copies import copied
from tests.test_package_internal_names import LEAKS
from tests.test_profile_render import world as render_world

world = render_world
ROLES = Path(__file__).resolve().parents[1] / "profiles" / "package" / "roles"
ROLE_SKILLS = {
    "master": "swarm-master",
    "engineer": "swarm-engineer",
    "cicd": "swarm-ci",
    "planner": "swarm-planner",
    "reviewer": "swarm-reviewer",
}
COMMON = (
    "agentihooks api --slug <slug> --as <name> join",
    "agentihooks api --slug <slug> --as <name> ack",
    "agentihooks msg reply <id>",
    "agentihooks msg close <id>",
    "agentihooks swarm <slug> handoff <doc>",
    "agentihooks swarm <slug> confirm-handoff",
)
WORKER = ("agentihooks swarm <slug> wait --on", "agentihooks swarm <slug> block", "agentihooks swarm <slug> done")
LOOP = {
    "master": (
        "--lane plan --kind plan --phase <phase>",
        "agentihooks swarm <slug> verdict",
        "--must",
        "agentihooks swarm <slug> restore-decision",
        "<!-- slice: <id> -->",
        "agentihooks api --slug <slug> --as <name> publish-plan",
        "--plan-slice <id>",
    ),
    "engineer": (*WORKER, "agentihooks swarm <slug> issue <url>", "agentihooks swarm <slug> pr <url>", "--pr <url>"),
    "cicd": (*WORKER, "agentihooks swarm <slug> pr <url>", "--pr <url>", "--command", "--output"),
    "planner": (*WORKER, "publish-plan", "--slice <ids>", "--must", "--check", "--judge"),
    "reviewer": (*WORKER, "agentihooks msg send <author>", "--finding <url>"),
}
PARSERS = {"swarm": lambda argv: swarm_parser().parse_args(argv), "msg": lambda argv: msg_parser().parse_args(argv)}
PARSERS["ledger"] = PARSERS["api"] = lambda argv: ledger_parser().parse_args(argv)
PARSERS["seat"] = lambda argv: seat_parser().parse_args(argv)
PARSERS["forge"] = lambda argv: forge_parse(argv)
PARSERS["review"] = lambda argv: review_parser().parse_args(argv)
PARSERS["claude"] = lambda argv: claude_login_parser().parse_args(argv[argv.index("login") + 1 :])


def _skill(role: str) -> Path:
    return ROLES / role / ".claude" / "skills" / ROLE_SKILLS[role] / "SKILL.md"


def test_planner_guidance_nests_task_headings_with_slice_anchors():
    text = " ".join(_skill("planner").read_text().split())

    assert (
        "Put each phase under a heading with its exact title, each task section "
        "under a heading one level deeper, and one unique `<!-- slice: <id> -->` "
        "anchor immediately before each task heading."
    ) in text


@pytest.mark.parametrize(
    "guidance",
    [
        ROLES / "master" / "CLAUDE.md",
        ROLES / "planner" / "CLAUDE.md",
        _skill("master"),
        _skill("planner"),
        ROLES.parent / "skills" / "init-swarm" / "SKILL.md",
        ROLES.parent / "skills" / "take-master" / "SKILL.md",
    ],
)
def test_plan_publishers_distinguish_full_plans_from_standalone_tasks(guidance: Path) -> None:
    text = " ".join(guidance.read_text().split())
    rules = (
        "A full plan is a plan file a master or planner writes and publishes "
        "to the artifacts; every task built from it carries its slice.",
        "A standalone task that a master or planner expands because it grew "
        "wide becomes a plan: write and publish the plan with slice markers, "
        "then add its tasks with their slices.",
        "Small self explanatory changes, such as a style tweak or a loose "
        "layout change, stay standalone and never get a plan.",
    )

    assert [rule for rule in rules if rule not in text] == []


def _commands(text: str) -> list[str]:
    inline = re.findall(r"`([^`\n]+)`", text)
    return [span for span in [*inline, *_fenced(text)] if span.startswith("agentihooks ")]


def _fenced(text: str) -> list[str]:
    lines: list[str] = []
    pending = ""
    inside = False
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("```"):
            lines += [pending.rstrip()] if pending else []
            inside, pending = not inside, ""
        elif inside and line.endswith("\\"):
            pending += line[:-1].rstrip() + " "
        elif inside:
            lines.append(pending + line)
            pending = ""
    return lines


def _argv(command: str) -> tuple[str, list[str]]:
    tokens = [t.split("|")[0] for t in shlex.split(command)[1:] if t != "..."]
    tokens = ["x" if re.fullmatch(r"<[^>]+>", t) else t for t in tokens]
    if tokens[0] == "swarm" and tokens[1] == "<slug>":
        tokens[1] = "s"
    return tokens[0], tokens[1:]


@pytest.mark.parametrize("role", ROLE_SKILLS)
def test_role_skill_passes_the_skill_gate(role):
    skill = _skill(role)
    _, front, body = skill.read_text().split("---", 2)
    meta = yaml.safe_load(front)

    assert meta["name"] == skill.parent.name == ROLE_SKILLS[role]
    assert 0 < len(meta["description"]) <= 1024 and not re.search("[<>]", meta["description"])
    assert len(body.splitlines()) < 500
    evals = json.loads((skill.parent / "evals" / "evals.json").read_text())
    assert len(evals) >= 3 and all(e["query"] and e["expected_behavior"] for e in evals)


@pytest.mark.parametrize("role", ROLE_SKILLS)
def test_role_skill_names_nothing_internal(role):
    folder = _skill(role).parent
    leaks = {p.name: LEAKS.findall(p.read_text()) for p in folder.rglob("*") if p.is_file()}

    assert {name: found for name, found in leaks.items() if found} == {}
    assert "~/.claude/skills" not in _skill(role).read_text()


@pytest.mark.parametrize("planted", ["the anton cluster", "see the manifesto", "host 10.0.0.12", "gateway tools"])
def test_leak_check_turns_red_on_a_planted_name(planted):
    assert LEAKS.search(planted)


@pytest.mark.parametrize("role", ROLE_SKILLS)
def test_role_skill_covers_its_loop(role):
    text = _skill(role).read_text()

    assert [step for step in (*COMMON, *LOOP[role]) if step not in text] == []


@pytest.mark.feature("role-skill-commands-parse")
@pytest.mark.parametrize("role", ROLE_SKILLS)
def test_every_role_skill_command_parses(role: str) -> None:
    _parse_each(_commands(_skill(role).read_text()))


@pytest.mark.feature("swarm-roles-keep-no-ledger-watch")
@pytest.mark.parametrize("role", ROLE_SKILLS)
def test_a_swarm_role_is_told_the_inbox_brings_operator_writes_and_to_keep_no_ledger_watch(role: str) -> None:
    told = {
        str(path.relative_to(ROLES)): path.read_text()
        for path in (ROLES / role).rglob("*")
        if path.suffix in (".md", ".json")
    }

    asked = re.compile(r"ledger\s+watch\s+<slug>|keeps?\s+(?:its|the ledger)\s+watch")
    assert [name for name, text in told.items() if asked.search(text)] == []
    assert "operator writes reach you as inbox messages" in " ".join(_skill(role).read_text().split())


def _parse_each(commands: list[str]) -> None:
    assert commands
    for command in commands:
        tool, argv = _argv(command)
        assert PARSERS[tool](argv), command


@pytest.mark.feature("role-skill-commands-parse")
def test_commands_reads_fenced_blocks_with_continuations() -> None:
    commands = _commands(_skill("reviewer").read_text())

    assert "agentihooks forge read 123 --remote https://github.com/owner/repo.git --forge github" in commands
    assert (
        "agentihooks review post https://github.com/owner/repo/pull/123 --slug <slug> "
        "--finding '<first finding>' --finding '<next finding>'"
    ) in commands
    assert _commands("```bash\nagentihooks forge read 1 \\\n  --forge github \\\n```\n") == [
        "agentihooks forge read 1 --forge github"
    ]


FENCED_FORGE = (
    "Read the change request:\n\n   ```bash\n   agentihooks forge read {number} \\\n"
    "     --remote https://github.com/owner/repo.git \\\n     --forge {kind}\n   ```\n"
)


@pytest.mark.feature("role-skill-commands-parse")
@pytest.mark.parametrize(("number", "kind"), [("notanumber", "github"), ("123", "bitbucket")])
def test_a_planted_bad_forge_command_in_a_fence_turns_the_parse_check_red(number: str, kind: str) -> None:
    _parse_each(_commands(FENCED_FORGE.format(number="123", kind="github")))

    with pytest.raises(SystemExit):
        _parse_each(_commands(FENCED_FORGE.format(number=number, kind=kind)))


@pytest.mark.parametrize("role", ROLE_SKILLS)
def test_role_home_lists_its_own_role_skill_only(world, role):
    from scripts.profiles import render

    world["install"]._save_state({})
    out = render.render_claude(role)

    listed = {p.name for p in (out / "skills").iterdir()}
    assert ROLE_SKILLS[role] in listed
    assert listed & set(ROLE_SKILLS.values()) == {ROLE_SKILLS[role]}
    assert copied(out / "skills" / ROLE_SKILLS[role], _skill(role).parent)
    assert f"{ROLE_SKILLS[role]} skill" in (ROLES / role / "CLAUDE.md").read_text()


@pytest.mark.parametrize(
    "skill",
    [
        _skill("engineer"),
        ROLES / "engineer" / ".claude" / "rules" / "engineer-role.md",
        ROLES.parent / "skills" / "worktree" / "SKILL.md",
    ],
)
def test_engineer_guidance_dequeues_a_queued_pull_request_before_pushing_a_fix(skill):
    text = " ".join(skill.read_text().split())
    steps = (
        "only queues",
        "agentihooks swarm <slug> merge queue",
        "refuses a push",
        "dequeue it first",
        "agentihooks swarm <slug> merge dequeue",
        "then push",
        "checks pass",
        "queue it again",
    )

    assert [step for step in steps if step not in text] == []
    assert [text.index(step) for step in steps] == sorted(text.index(step) for step in steps)


@pytest.mark.parametrize(
    "skill",
    [
        _skill("engineer"),
        ROLES / "engineer" / ".claude" / "rules" / "engineer-role.md",
        ROLES / "cicd" / ".claude" / "skills" / "swarm-ci" / "SKILL.md",
        ROLES / "master" / "CLAUDE.md",
        ROLES / "master" / ".claude" / "rules" / "master-role.md",
    ],
)
def test_swarm_engineer_guidance_names_no_raw_gh_merge_or_dequeue_mutation(skill):
    text = skill.read_text()

    assert [raw for raw in ("dequeuePullRequest", "gh pr merge") if raw in text] == []


@pytest.mark.parametrize(
    "guidance",
    [
        ROLES / "cicd" / ".claude" / "skills" / "swarm-ci" / "SKILL.md",
        ROLES / "master" / "CLAUDE.md",
    ],
)
def test_ci_and_master_guidance_queues_instead_of_merging(guidance):
    text = " ".join(guidance.read_text().split())

    assert "agentihooks swarm <slug> merge queue <url>" in text
    assert "merge on green" not in text.lower()


def test_master_role_rule_names_no_merge_on_green() -> None:
    """The master role rule never tells the master to merge on green."""
    text = " ".join((ROLES / "master" / ".claude" / "rules" / "master-role.md").read_text().split())

    assert "merge on green" not in text.lower()


@pytest.mark.parametrize("role", sorted(p.name for p in ROLES.iterdir() if (p / "CLAUDE.md").is_file()))
def test_role_rules_repeat_no_line_of_the_role_persona(role: str) -> None:
    """A package role's rule files carry no bullet line its CLAUDE.md already states."""
    persona = (ROLES / role / "CLAUDE.md").read_text().splitlines()
    stated = {" ".join(line.split()) for line in persona if line.lstrip().startswith("- ")}
    repeated = [
        f"{rule.name}: {line.strip()}"
        for rule in sorted((ROLES / role / ".claude" / "rules").glob("*.md"))
        for line in rule.read_text().splitlines()
        if line.lstrip().startswith("- ") and " ".join(line.split()) in stated
    ]

    assert repeated == []


def test_rendered_qa_persona_reads_tests_from_ci_only(world):
    from scripts.profiles import render

    world["install"]._save_state({})
    persona = " ".join((render.render_claude("qa") / "CLAUDE.md").read_text().split())

    assert "run the gates, mutation and smoke runs" not in persona
    assert "runs the gates" not in (ROLES / "qa" / "profile.yml").read_text()
    steps = ("results from their CI runs", "not on this machine", "AGENTIHOOKS_ALLOW_LOCAL_TEST_RUN")
    assert [step for step in steps if step not in persona] == []


def test_rendered_swarm_engineer_skill_reads_red_and_green_in_ci(world):
    from scripts.profiles import render

    world["install"]._save_state({})
    out = render.render_claude("engineer")
    text = " ".join((out / "skills" / "swarm-engineer" / "SKILL.md").read_text().split())

    assert "lint and tests green" not in text
    assert "preflight" not in text
    steps = (
        "push the branch at that first push with no pull request",
        "read the test red in CI in a Proofs run on the branch",
        "read it green in CI",
        "AGENTIHOOKS_ALLOW_LOCAL_TEST_RUN",
    )
    assert [step for step in steps if step not in text] == []
    assert [text.index(step) for step in steps] == sorted(text.index(step) for step in steps)


MASTER_POOL = (
    "masters-step",
    "`master@<slug>`",
    "`master-2@<slug>`",
    "first in first out",
    "exactly one",
    "skipping a master that is gone or being retired by the tick",
    "with the same id",
    "Items from the operator bypass the pool and go to the front door",
    "behaves exactly as a single master swarm",
    "agentihooks swarm <slug> masters-channel say",
    "agentihooks swarm <slug> masters-channel read",
    "ten minutes",
    "MASTER_INBOX_CLASSIFIER_WITH_FALLBACKS",
    "Claude and Codex",
)


def _section(text: str, heading: str, until: str = "\n## ") -> str:
    start = text.index(heading)
    end = text.find(until, start + len(heading))
    return text[start : end if end != -1 else len(text)]


def test_rendered_claude_and_codex_masters_carry_the_same_master_pool(world):
    from scripts.profiles import render

    out = render.render_codex("package:master")
    claude = out.parent / "claude"
    pools = {
        home: _section(persona.read_text(), "## Master pool")
        for home, persona in (("claude", claude / "CLAUDE.md"), ("codex", out / "AGENTS.md"))
    }
    skills = {
        home: root / "skills" / "swarm-master" / "SKILL.md" for home, root in (("claude", claude), ("codex", out))
    }

    assert pools["claude"] == pools["codex"]
    assert [phrase for phrase in MASTER_POOL if phrase not in " ".join(pools["claude"].split())] == []
    assert all(copied(skill.parent, _skill("master").parent) for skill in skills.values())
    skill = " ".join(_section(skills["codex"].read_text(), "## Master pool").split())
    assert [phrase for phrase in MASTER_POOL if phrase not in skill] == []


MASTER_SCALING = (
    "keeps automatic scaling on",
    "agentihooks balance",
    "agentihooks swarm <slug> autoscale",
    "before stating capacity",
    "nothing past host room",
)


def test_rendered_claude_and_codex_masters_carry_the_scaling_rule(world):
    from scripts.profiles import render

    out = render.render_codex("package:master")
    claude = out.parent / "claude"
    rules = {
        home: " ".join(_section(persona.read_text(), "## Scaling").split())
        for home, persona in (("claude", claude / "CLAUDE.md"), ("codex", out / "AGENTS.md"))
    }
    skill = " ".join(_section((claude / "skills" / "swarm-master" / "SKILL.md").read_text(), "## Scaling").split())

    assert rules["claude"] == rules["codex"]
    assert [phrase for phrase in MASTER_SCALING if phrase not in rules["claude"]] == []
    assert [phrase for phrase in MASTER_SCALING if phrase not in skill] == []


@pytest.mark.feature("master-quota-login-guidance")
def test_rendered_masters_ask_through_the_inbox_for_a_master_login_slot(world: object) -> None:
    from scripts.profiles import render

    out = render.render_codex("package:master")
    assert out is not None
    advice = (
        "When every master login slot is spent, ask through the inbox for a slot added with "
        "`agentihooks claude login --master`."
    )
    for persona in (out.parent / "claude" / "CLAUDE.md", out / "AGENTS.md"):
        assert advice in persona.read_text()


def test_swarm_docs_describe_the_master_pool_for_claude_and_codex():
    docs = ROLES.parents[2] / "docs" / "pillars" / "swarm.md"
    text = " ".join(_section(docs.read_text(), "### Master pool", "\n### ").split())
    phrases = [phrase.replace("<slug>", "<id>") for phrase in MASTER_POOL]

    assert [phrase for phrase in phrases if phrase not in text] == []


@pytest.mark.feature("package-fastmcp-doctrine")
def test_fastmcp_build_passes_the_package_skill_standard() -> None:
    skill = Path(__file__).resolve().parents[1] / "profiles" / "package" / "skills" / "fastmcp-build"
    _, front, body = (skill / "SKILL.md").read_text().split("---", 2)
    meta = yaml.safe_load(front)
    assert meta["name"] == skill.name
    assert 0 < len(meta["description"]) <= 1024 and not re.search("[<>]", meta["description"])
    assert len(body.splitlines()) < 500
    evals = json.loads((skill / "evals" / "evals.json").read_text())
    assert len(evals) >= 3 and all(item["query"] and item["expected_behavior"] for item in evals)
    for reference in ("composition_root.py", "provider.py", "connector.py"):
        assert (skill / "references" / reference).is_file()
        assert f"(references/{reference})" in body
    for step in ("doctrine://fastmcp/1", "contract test", "fastmcp inspect", "fastmcp_lint"):
        assert step in body


@pytest.mark.asyncio
@pytest.mark.feature("package-fastmcp-doctrine")
@pytest.mark.xdist_group("mcp-sdk")
async def test_fastmcp_reference_contracts(tmp_path: Path) -> None:
    import runpy

    from fastmcp import Client, FastMCP
    from fastmcp.exceptions import ToolError
    from mcp.types import TextResourceContents

    skill = Path(__file__).resolve().parents[1] / "profiles" / "package" / "skills" / "fastmcp-build"
    root = tmp_path / "runbooks"
    root.mkdir()
    (root / "start.md").write_text("# Start")
    private = tmp_path / "private.md"
    private.write_text("private")
    (root / "escape.md").symlink_to(private)
    composition = runpy.run_path(str(skill / "references" / "composition_root.py"))
    server = composition["build_server"](root)
    async with Client(server, mode="legacy") as client:
        assert [tool.name for tool in await client.list_tools()] == ["read_runbook"]
        assert (await client.call_tool("read_runbook", {"path": "start.md"})).data == "# Start"
        contents = await client.read_resource("runbook://start.md")
        assert isinstance(contents[0], TextResourceContents)
        assert contents[0].text == "# Start"
        for path in ("../private.md", "escape.md", str(private)):
            with pytest.raises(ToolError, match="inside the runbook root"):
                await client.call_tool("read_runbook", {"path": path})
    provider = runpy.run_path(str(skill / "references" / "provider.py"))
    notes = FastMCP("notes", on_duplicate="error")
    notes.add_provider(provider["NotesProvider"]({"first": "public note"}))
    async with Client(notes) as client:
        assert [tool.name for tool in await client.list_tools()] == ["lookup_note"]
        assert (await client.call_tool("lookup_note", {"name": "first"})).data == "public note"
        with pytest.raises(ToolError, match="notes catalog"):
            await client.call_tool("lookup_note", {"name": "absent"})
    connector = runpy.run_path(str(skill / "references" / "connector.py"))
    assert (await connector["decline"]("question", object, object(), object())).action == "decline"
    with pytest.raises(ValueError, match="concrete caller"):
        connector["connect"]("http://127.0.0.1:8000/mcp", "${CALLER}")
