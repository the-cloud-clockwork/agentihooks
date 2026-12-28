from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

from fastmcp.exceptions import PromptError
from fastmcp.prompts import Message, Prompt, PromptArgument, PromptResult

from hooks.mcp import _session
from hooks.mcp._library import Home, caller_home
from hooks.mcp.doctrine import NETWORK
from scripts.mcp_serving import doctrine
from scripts.profiles.sidecar import DoctrineError


@dataclass(frozen=True)
class Workflow:
    lead: str
    sections: tuple[str, ...]
    skills: tuple[str, ...]
    templates: tuple[str, ...] = ()


WORKFLOWS = {
    "release_dance": Workflow(
        "Release this repository following its release instructions.", ("ci.4.1",), ("dev-cycle",)
    ),
    "audit_ci": Workflow("Audit the repository CI against the Delivery manifesto.", ("delivery.0",), ("audit-ci",)),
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
    found = await caller_home()
    if found is None:
        raise PromptError(NETWORK)
    return found


def sources(workflow: Workflow) -> tuple[str, ...]:
    return (*workflow.sections, *(f"skill/{skill}" for skill in workflow.skills))


def available(name: str, caller: Home) -> bool:
    indexed = {value for row in doctrine.entries(caller) for value in (row.id, row.source)}
    return all(source in indexed for source in sources(WORKFLOWS[name]))


def release_section() -> str:
    from pathlib import Path

    file = Path(_session.caller_folder()) / "CLAUDE.md"
    try:
        text = file.read_text()
    except OSError as exc:
        raise PromptError("Missing repository CLAUDE.md release instructions") from exc
    lines = text.splitlines()
    start = next(
        (i for i, line in enumerate(lines) if re.fullmatch(r"#{1,6}\s+Release dance\s*#*\s*", line, re.IGNORECASE)),
        None,
    )
    if start is None:
        raise PromptError("Missing Release dance section in repository CLAUDE.md")
    level = len(lines[start]) - len(lines[start].lstrip("#"))
    end = next((i for i in range(start + 1, len(lines)) if re.match(rf"^#{{1,{level}}}\s", lines[i])), len(lines))
    return "\n".join(lines[start:end])


async def compose(name: str, caller: Home, request: str) -> PromptResult:
    workflow = WORKFLOWS[name]
    parts = [workflow.lead, *([f"Asked for: {request}"] if request else [])]
    for source in sources(workflow):
        try:
            digest, _mime, _meta = await asyncio.to_thread(doctrine.render, caller, source, "digest")
            text, _mime, _meta = await asyncio.to_thread(doctrine.render, caller, source)
        except (DoctrineError, ValueError, StopIteration) as exc:
            raise PromptError(f"Missing workflow doctrine: {source}") from exc
        parts.extend((f"{source}: {digest}", text))
    if name == "release_dance":
        parts.append(await asyncio.to_thread(release_section))
    parts.extend(f"skill://{quote(skill, safe='')}/SKILL.md" for skill in workflow.skills)
    parts.extend(f"template://{template}" for template in workflow.templates)
    return PromptResult(messages=[Message("\n\n".join(parts), role="user")])


class WorkflowPrompt(Prompt):
    async def render(self, arguments: dict[str, Any] | None = None) -> PromptResult:
        values = arguments or {}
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


def prompts(caller: Home) -> list[Prompt]:
    return [
        WorkflowPrompt(
            name=name,
            description=workflow.lead,
            arguments=[
                PromptArgument(
                    name="request", description="What this workflow concerns, at most 4000 characters.", required=False
                )
            ],
        )
        for name, workflow in WORKFLOWS.items()
        if available(name, caller)
    ]
