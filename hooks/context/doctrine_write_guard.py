"""Budget guard for doctrine files: no write leaves a persona, rule, manifesto section, template, skill description,
instructions file or sidecar over its budget.

Each file is judged on the text the call would leave. A text already over its budget may still shrink, so an oversized
file stays repairable. It guards the profiles of an agentihooks checkout and the repositories of the registered bundles
and linked profiles, in their worktrees too.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from pathlib import Path, PurePath
from typing import Any, cast

from hooks import config
from hooks.context import conditions, profile_chain, written
from hooks.context.injection_budget import units
from hooks.hook_manager import BlockAction

INSTRUCTIONS = PurePath("hooks/mcp/_instructions.md")
PACKAGE = Path("profiles/package/doctrine.yaml")
SIDECAR = "doctrine.yaml"
MANIFESTO = "manifesto"


def refusal(kind: str, actual: int, limit: int) -> str:
    return f"BLOCKED: {kind} would be {actual} chars > limit {limit}; see docs/reference/doctrine.md#budgets"


def _of_a_role(relative: PurePath) -> bool:
    """Whether the file belongs to a role: a folder of the package roles, or a bundle profile that overlays one."""
    holder = "roles" if "roles" in relative.parts[:-1] else "profiles"
    folders = relative.parts[:-1]
    name = folders[folders.index(holder) + 1 :][:1] if holder in folders else ()
    return bool(name) and (profile_chain.PACKAGE_ROLES / name[0]).is_dir()


def _kind(relative: PurePath) -> str | None:
    name, parent = relative.name, relative.parent
    if relative == INSTRUCTIONS:
        return "instructions"
    if name == "SKILL.md" and parent.parent.name == "skills":
        return "skill_description"
    if name == "CLAUDE.md" and (parent.name == ".claude" or parent.parent.name in ("profiles", "roles")):
        return "role" if _of_a_role(relative) else "kernel"
    if relative.suffix == ".md" and parent.name == "rules":
        return "role" if _of_a_role(relative) else "section"
    if relative.suffix == ".md" and parent.name == "manifestos":
        return MANIFESTO
    return "section" if "templates" in parent.parts else None


def _main_checkout(root: Path) -> Path:
    """The checkout a worktree belongs to, read from its ``.git`` file; any other root is its own."""
    marker = root / ".git"
    if marker.is_file():
        folder = root / marker.read_text().removeprefix("gitdir:").strip()
        if (folder / "commondir").is_file():
            return (folder / (folder / "commondir").read_text().strip()).resolve().parent
    return root.resolve()


def _registered() -> list[Path]:
    """The roots of the registered bundles and of the repositories the linked profiles live in."""
    state = cast(Callable[[], dict[str, Any]], profile_chain.read_state)()
    linked = cast(Callable[[dict[str, Any]], dict[str, Path]], profile_chain.linked_profiles)
    named = [*(path for _, path in profile_chain.bundle_roots(state)), *linked(state).values()]
    return [_main_checkout(conditions.repo_root(path) or path) for path in named]


def _located(path: Path) -> tuple[Path, PurePath] | None:
    root = conditions.repo_root(path.parent)
    if root is None:
        root = next((held for held in _registered() if path.is_relative_to(held)), None)
    return (root, path.relative_to(root)) if root else None


def _guarded(root: Path, relative: PurePath) -> bool:
    if (root / PACKAGE).is_file():
        return relative.parts[0] == "profiles" or relative == INSTRUCTIONS
    return _main_checkout(root) in _registered()


def _held_to(path: Path) -> str | None:
    """The kind a file is held to by its place, or nothing outside every guarded folder."""
    place = _located(path)
    kind = _kind(place[1]) if place else None
    return kind if place and kind and _guarded(*place) else None


def _texts(kind: str, text: str) -> dict[tuple[str, str], str]:
    """The limited texts of a file, by their budget and by the name the refusal gives them."""
    from hooks.doctrine import slicer
    from scripts.profiles.doctrine import describe

    if kind == "skill_description":
        return {(kind, "its description"): describe(text)}
    if kind == "instructions":
        return {(kind, "the file"): text, ("instructions_head", "its opening"): text.split("\n\n", 1)[0]}
    if kind != MANIFESTO:
        return {(kind, "the file"): text}
    sections = slicer.sections(text)
    body = config.manifesto_body(text=text)
    opening = body[: len(body) - sum(len(section.text) for section in sections)]
    named = {("section", f"section {part.number}"): part.text for part in sorted(sections, key=lambda s: units(s.text))}
    return {("section", "the text before its first section"): opening, **named}


def _over(kind: str, found: written.Written) -> list[str]:
    from hooks.doctrine import budget

    before = _texts(kind, found.before)
    refused: list[str] = []
    for key, text in _texts(kind, found.after).items():
        broken = budget.measure(key[0], text)
        if broken and broken.actual > units(before.get(key, "")):
            refused.append(f"{refusal(broken.kind, broken.actual, broken.limit)}. {found.path}: {key[1]}.")
    return refused


def check(payload: Mapping[str, Any]) -> None:
    """Raise BlockAction when the write would grow a doctrine text over its budget."""
    refused: list[str] = []
    for found in written.results(payload):
        if found.path.name == SIDECAR:
            from hooks.context import sidecar_size

            sidecar_size.judge(found)
            continue
        kind = _held_to(found.path.absolute()) or _held_to(found.path.resolve())
        if kind:
            refused += _over(kind, found)
    if refused:
        raise BlockAction("\n".join([*refused, "Say it shorter, or move the rest into a document read on demand."]))
