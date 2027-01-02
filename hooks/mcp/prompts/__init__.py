from __future__ import annotations

import asyncio
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

from hooks.mcp import _session
from hooks.mcp._library import Home, caller_home
from hooks.mcp.doctrine import NETWORK
from scripts.mcp_serving import doctrine
from scripts.profiles.sidecar import DoctrineError

if TYPE_CHECKING:
    from fastmcp.prompts import Prompt, PromptArgument, PromptResult

WORDS = tuple(f"word_{position}" for position in range(2, 51))
CUT = "[more words may have been typed than arrived: the command line holds the whole request]"


@dataclass(frozen=True)
class Workflow:
    lead: str
    sections: tuple[str, ...]
    skills: tuple[str, ...]
    templates: tuple[str, ...] = ()


DANCE = "the release dance itself: read resource doctrine://ci/4.1"
WORKFLOWS = {
    "release_dance": Workflow(
        "Release this repository following its release instructions.", ("ci.4.1",), ("dev-cycle",)
    ),
    "audit_ci": Workflow(
        "Audit the repository CI against the Delivery manifesto.", ("DELIVERY-REQUIREMENTS-MANIFESTO#0",), ("audit-ci",)
    ),
    "handoff": Workflow(
        "Write the handoff of the work in this session.", ("rule/handoffs",), ("handoff",), ("handoff/handoff-v2",)
    ),
    "init_swarm": Workflow(
        "Initialize the swarm from the agreed plan.", (), ("init-swarm",), ("ledger/ledger-content",)
    ),
    "take_master": Workflow(
        "Take responsibility for the swarm as master.", (), ("take-master",), ("ledger/ledger-content",)
    ),
}


async def home() -> Home:
    from fastmcp.exceptions import PromptError

    found = await caller_home()
    if found is None:
        raise PromptError(NETWORK)
    return found


def sources(workflow: Workflow) -> tuple[str, ...]:
    return (*workflow.sections, *(f"skill/{skill}" for skill in workflow.skills))


def available(name: str, caller: Home) -> bool:
    indexed = {value for row in doctrine.entries(caller) for value in (row.id, row.source)}
    return all(source in indexed for source in sources(WORKFLOWS[name]))


def heading(line: str) -> tuple[int, str]:
    parts = line.split(maxsplit=1)
    if len(parts) != 2 or not line.startswith("#"):
        return 0, ""
    marker, title = parts
    if marker.strip("#") or len(marker) > 6:
        return 0, ""
    return len(marker), title.rstrip("#").strip()


def release_section() -> str:
    from fastmcp.exceptions import PromptError

    try:
        file = Path(_session.caller_folder()) / "CLAUDE.md"
    except ValueError as exc:
        raise PromptError(f"{exc}; source={_session.caller_folder_source()}; {DANCE}") from exc
    location = f"{str(file)!r}; source={_session.caller_folder_source()}"
    try:
        text = file.read_text()
    except OSError as exc:
        raise PromptError(f"Missing repository CLAUDE.md release instructions: {location}; {DANCE}") from exc
    lines = text.splitlines()
    start = next((i for i, line in enumerate(lines) if heading(line)[1].casefold() == "release dance"), None)
    if start is None:
        raise PromptError(f"Missing Release dance section in repository CLAUDE.md: {location}; {DANCE}")
    level = heading(lines[start])[0]
    end = next((i for i in range(start + 1, len(lines)) if 0 < heading(lines[i])[0] <= level), len(lines))
    return "\n".join(lines[start:end])


def handoff_links(caller: Home) -> list[str]:
    links: list[str] = []
    document = caller.documents.get("CI-MANIFESTO#12")
    if document is not None:
        uri = "doctrine://docs/" + quote(document.id, safe="/")
        links.append(f"- {document.id}: {document.digest or document.description} ({uri})")
    links.extend(
        "- doctrine://assets/" + quote(key, safe="/")
        for key in caller.assets
        if key.startswith(("skill/handoff/", "CI-MANIFESTO#12/"))
    )
    return links


async def compose(name: str, caller: Home, request: str) -> PromptResult:
    from fastmcp.exceptions import PromptError
    from fastmcp.prompts import Message, PromptResult

    workflow = WORKFLOWS[name]
    parts = [workflow.lead, *([f"Asked for: {request}"] if request else [])]
    for source in sources(workflow):
        try:
            digest, _mime, _meta = await asyncio.to_thread(doctrine.render, caller, source, "digest")
            text, _mime, _meta = await asyncio.to_thread(doctrine.render, caller, source)
        except (DoctrineError, ValueError, StopIteration) as exc:
            raise PromptError(f"Missing workflow doctrine: {source}") from exc
        if len(text) > 60_000:
            text = text[:60_000] + f"\n\n[cut at character 60000 of {len(text)}: read on with offset=60000]"
        parts.extend((f"{source}: {digest}", text))
    if name == "handoff":
        parts.extend(handoff_links(caller))
    if name == "release_dance":
        parts.append(await asyncio.to_thread(release_section))
    parts.extend(f"skill://{quote(skill, safe='')}/SKILL.md" for skill in workflow.skills)
    parts.extend(f"template://{template}" for template in workflow.templates)
    return PromptResult(messages=[Message("\n\n".join(parts), role="user")])


def words() -> list[PromptArgument]:
    """Arguments for the words after the first: Claude Code gives each declared argument one word and drops the rest."""
    from fastmcp.prompts import PromptArgument

    if _session.caller_value(_session.TARGET) not in ("", "claude"):
        return []
    return [PromptArgument(name=name, required=False) for name in WORDS]


def joined(arguments: dict[str, Any] | None) -> dict[str, Any]:
    from fastmcp.exceptions import PromptError

    values = dict(arguments or {})
    rest = [values.pop(name) for name in WORDS if name in values]
    if not rest:
        return values
    parts = [values.get("request", ""), *rest]
    if not all(isinstance(part, str) for part in parts):
        raise PromptError("Every word of a request must be a string")
    if len(rest) == len(WORDS):
        parts.append(CUT)
    return {**values, "request": " ".join(filter(None, parts))}


def prompts(caller: Home) -> list[Prompt]:
    from fastmcp.exceptions import PromptError
    from fastmcp.prompts import Prompt, PromptArgument

    class WorkflowPrompt(Prompt):
        async def render(self, arguments: dict[str, Any] | None = None) -> PromptResult:
            values = joined(arguments)
            if set(values) - {"request"}:
                raise PromptError("Unexpected workflow arguments; only request is accepted")
            request = values.get("request", "")
            if not isinstance(request, str) or len(request) > 4000:
                raise PromptError("Workflow request must be a string of at most 4000 characters")
            from .audit_ci import audit_ci
            from .handoff import handoff
            from .init_swarm import init_swarm
            from .release_dance import release_dance
            from .take_master import take_master

            builders = {
                "release_dance": release_dance,
                "audit_ci": audit_ci,
                "handoff": handoff,
                "init_swarm": init_swarm,
                "take_master": take_master,
            }
            return await builders[self.name](request)

    return [
        WorkflowPrompt(
            name=name,
            description=workflow.lead,
            arguments=[
                PromptArgument(
                    name="request", description="What this workflow concerns, at most 4000 characters.", required=False
                ),
                *words(),
            ],
        )
        for name, workflow in WORKFLOWS.items()
        if available(name, caller)
    ]
