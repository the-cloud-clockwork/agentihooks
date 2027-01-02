"""What a home rendered with disclosure on takes from the doctrine compiler: start text, path rules, trigger rows."""

from __future__ import annotations

import json
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import asdict, dataclass, replace
from functools import reduce
from pathlib import Path

from hooks.config import manifesto_name
from hooks.context import profile_chain, quarantine
from hooks.doctrine import index, loader, slicer
from hooks.doctrine.layers import Layer
from hooks.doctrine.schema import Doctrine, FrontDoor, RuleEntry, Section, merge_front
from scripts.doctrine.compile import MCP_POINTER, Compiled, compile, fold
from scripts.profiles import doctrine, sidecar, sources
from scripts.targets._common import linked_profile_names

KEY = "compiled"
RULES = "rules"
OPENING = "CLAUDE.md"
PREFIX = "rule/"
TRIGGERS = ".agentihooks-triggers.json"
JOINER = "\n\n---\n\n"

Dirs = Sequence[tuple[str, Path]]


@dataclass(frozen=True)
class Origin:
    """A layer's doctrine and the file its ids without one of their own come from."""

    file: Path
    doctrine: Doctrine


def _path_rule(path: Path, known: Mapping[str, Section]) -> RuleEntry:
    """A rule file that names paths, with the digest, level, tools and roles its doctrine entry gives it. Its id is the
    dotted one, so an entry for other roles never replaces the section of the same rule."""
    text = path.read_text()
    body = quarantine.annotate(doctrine.front(text)[1], sources.source(path))
    name = next((name for name in (f"{PREFIX}{path.stem}", path.stem) if name in known), f"{PREFIX}{path.stem}")
    entry = known.get(name) or Section(doctrine.describe(text), (), (), {})
    globs = entry.paths or tuple(doctrine.rule_paths(text))
    return RuleEntry(
        entry.digest or doctrine.describe(text),
        entry.triggers,
        entry.enforcements,
        {},
        name.replace(index.RULE, index.DOTTED_RULE, 1),
        entry.level if isinstance(entry, RuleEntry) else "trigger",
        entry.roles,
        title=entry.title,
        text=body,
        path=path,
        paths=globs,
        content=entry.content,
    )


def _named(held: Doctrine, whole: Doctrine, excluded: Collection[str]) -> Doctrine:
    """A doctrine without the manifestos the profile excludes and the sections that stand in one."""
    if not excluded:
        return held
    gone = {name for name, stem in index.manifestos(whole.documents).items() if manifesto_name(stem) in excluded}

    def stays(section: Section) -> bool:
        stem, numbered, _ = section.id.partition("#")
        left_out = bool(numbered) and manifesto_name(stem) in excluded
        return not left_out and index.owner(section.id, whole.documents, section.document) not in gone

    return replace(
        held,
        documents={name: document for name, document in held.documents.items() if name not in gone},
        sections={name: section for name, section in held.sections.items() if stays(section)},
        rules={name: rule for name, rule in held.rules.items() if stays(rule)},
    )


def origins(layers: Sequence[Layer], rules: Mapping[str, Path], excluded: Collection[str] = ()) -> list[Origin]:
    """Each layer's doctrine with the roles its sections inherit across layers, then the rule files that name paths.
    A manifesto whose name is *excluded* is left out with its sections."""
    whole = loader.load(layers)
    found: list[Origin] = []
    for layer in layers:
        own = loader.load([layer])
        merged = replace(own, sections={key: whole.sections[key] for key in own.sections})
        found.append(Origin(layer.root / sidecar.NAME, _named(merged, whole, excluded)))
    entries = [*whole.sections.values(), *whole.rules.values()]
    known = {entry.id: entry for entry in fold(((entry.layer_rank, 0), entry) for entry in entries)}
    files = [_path_rule(path, known) for path in rules.values() if doctrine.path_rule(path.read_text())]
    return [*found, Origin(Path(), Doctrine(rules={rule.id: rule for rule in files}))]


def rows(found: Sequence[Origin]) -> list[sources.Named]:
    """One row per kernel entry, section and rule id, from the last layer that names it."""
    named: dict[str, sources.Named] = {}
    for origin in found:
        held = origin.doctrine
        for item in (*held.sections.values(), *held.rules.values()):
            name = index.canonical(item.id)
            named[name] = sources.Named(name, item.path or origin.file, item.digest or item.title)
        for entry in held.kernel.values():
            file = origin.file if entry.text else entry.path or origin.file
            named[entry.id] = sources.Named(entry.id, file, slicer.kernel_text(entry))
    return list(named.values())


def _roles(dirs: Dirs, kernel_files: Collection[Path] = ()) -> list[tuple[str, str]]:
    """The chain's own texts in order. An inherited parent goes under the role's name: it is no layer of its own."""
    parents = profile_chain.inherited(list(dirs))
    linked = {name.strip().casefold() for name in linked_profile_names()}
    names = [name for name, _ in dirs if name not in parents]
    role = next((name for name in names if name.strip().casefold() not in linked), names[0])
    found: list[tuple[str, str]] = []
    for name, path in dirs:
        file = path / "CLAUDE.md"
        text = file.read_text().strip() if file.is_file() and file.resolve() not in kernel_files else ""
        if text or name == role:
            marked = f"<!-- profile: {name} -->\n{text}" if text else ""
            found.append(((role if name in parents else name).removeprefix("package:"), marked))
    return found


def _kernel_files(found: Sequence[Origin]) -> set[Path]:
    entries = {key: entry for origin in found for key, entry in origin.doctrine.kernel.items()}
    return slicer.whole_paths(entries.values())


def _told(found: Sequence[Origin], dirs: Dirs) -> list[tuple[str, str]]:
    """The chain's own texts without the files the kernel already holds whole."""
    return _roles(dirs, _kernel_files(found))


def unmarked(found: Sequence[Origin], dirs: Dirs) -> list[str]:
    """The chain profiles whose own text the kernel holds whole, so that no marker in the start text names them."""
    held = _kernel_files(found)
    return [name for name, path in dirs if (path / OPENING).resolve() in held]


def front_skills(found: Sequence[Origin], dirs: Dirs) -> list[str]:
    """The front door skills for this chain: one that names roles only when the chain holds one of them."""
    held = {name for name, _ in _told(found, dirs)}
    front = reduce(merge_front, (origin.doctrine.front_door for origin in found), FrontDoor())
    return [name for name in front.skills if not (roles := front.skill_roles[name]) or held.intersection(roles)]


def without_role(dirs: Dirs) -> bool:
    """Whether the chain holds no package role, as the operator's own home."""
    roles = profile_chain.PACKAGE_ROLES
    return not any(path.parent == roles or (roles / name).is_dir() for name, path in dirs)


def has_own_door(found: Sequence[Origin], dirs: Dirs) -> bool:
    """Whether a doctrine file of one of these profiles names front door skills."""
    files = {path / sidecar.NAME for _, path in dirs}
    return any(origin.file in files and origin.doctrine.front_door.skills for origin in found)


def build(found: Sequence[Origin], dirs: Dirs) -> Compiled:
    return compile([origin.doctrine for origin in found], _told(found, dirs), "claude", without_role(dirs))


def start_text(compiled: Compiled, markers: tuple[str, str]) -> str:
    header, footer = markers
    return JOINER.join([header, compiled.kernel.strip(), compiled.role.strip()]) + f"\n\n{footer}\n"


def parts(persona: str, role: int) -> tuple[str, str]:
    """The kernel and the role of a written start text whose role holds *role* characters."""
    head, _, rest = persona.partition(f"{MCP_POINTER}{JOINER}")
    return head.partition(JOINER)[2] + MCP_POINTER, rest[:role]


def _place(doc: doctrine.Doc, place: str, rules: Mapping[str, str]) -> str:
    if doc.id.startswith(PREFIX) and (doc.id in rules or doc.id.removeprefix(PREFIX) in rules):
        return "path"
    if place == "front":
        return place
    return "role" if doc.group.startswith("profile/") else "demand"


def record(plan: doctrine.Plan, compiled: Compiled) -> doctrine.Plan:
    """The plan as the home records it: where each doc stands in the compiled start text, that text's loads and the
    opening text the home's doctrine server gives."""
    placed = {doc.id: _place(doc, plan.placed[doc.id], compiled.path_rules) for doc in plan.docs}
    kernel = compiled.kernel.replace(compiled.index, "", 1) if compiled.index else compiled.kernel
    parts = zip(doctrine.CLASSES, ([kernel], [compiled.role.strip()], [], [compiled.index]))
    opening = compiled.instructions_files.get(OPENING, "")
    sidecars = replace(plan.sidecars, instructions=opening) if plan.sidecars else None
    load = {name: doctrine.measure(part) for name, part in parts}
    aliases = {**{name: [stem] for name, stem in compiled.manifestos.items()}, **plan.aliases}
    return replace(plan, placed=placed, load=load, sidecars=sidecars, aliases=aliases)


def write(home: Path, compiled: Compiled, live: Callable[[str], str]) -> None:
    """The path rules as rule files and the trigger rows, each text passed through *live* first."""
    folder = home / RULES
    folder.mkdir()
    for name, text in compiled.path_rules.items():
        (folder / f"{name.removeprefix(PREFIX).replace('/', '-')}.md").write_text(live(text))
    table = {name: asdict(row) for name, row in compiled.triggers.items()}
    (home / TRIGGERS).write_text(json.dumps(table, indent=1, ensure_ascii=False) + "\n")
