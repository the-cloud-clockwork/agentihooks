"""What a home rendered with disclosure on takes from the doctrine compiler: start text, path rules, trigger rows."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, replace
from pathlib import Path

from hooks.context import profile_chain, quarantine
from hooks.doctrine import loader
from hooks.doctrine.layers import Layer
from hooks.doctrine.schema import Doctrine, RuleEntry
from scripts.doctrine.compile import Compiled, compile
from scripts.profiles import doctrine, sidecar, sources
from scripts.targets._common import linked_profile_names

KEY = "compiled"
RULES = "rules"
TRIGGERS = ".agentihooks-triggers.json"
JOINER = "\n\n---\n\n"

Dirs = Sequence[tuple[str, Path]]


@dataclass(frozen=True)
class Origin:
    """A layer's doctrine and the file its ids without one of their own come from."""

    file: Path
    doctrine: Doctrine


def _path_rule(name: str, path: Path) -> RuleEntry:
    text = path.read_text()
    body = quarantine.annotate(doctrine.front(text)[1], sources.source(path))
    globs = tuple(doctrine.rule_paths(text))
    return RuleEntry(doctrine.describe(text), (), (), {}, name, "trigger", text=body, path=path, paths=globs)


def origins(layers: Sequence[Layer], rules: Mapping[str, Path]) -> list[Origin]:
    """Each layer's doctrine with the roles its sections inherit across layers, after the rule files that name paths."""
    files = {path.stem: path for path in rules.values() if doctrine.path_rule(path.read_text())}
    found = [Origin(Path(), Doctrine(rules={name: _path_rule(name, path) for name, path in files.items()}))]
    whole = loader.load(layers)
    for layer in layers:
        own = loader.load([layer])
        merged = replace(own, sections={key: whole.sections[key] for key in own.sections})
        found.append(Origin(layer.root / sidecar.NAME, merged))
    return found


def rows(found: Sequence[Origin]) -> list[sources.Named]:
    """One row per kernel entry, section and rule id, from the last layer that names it."""
    named: dict[str, sources.Named] = {}
    for origin in found:
        held = origin.doctrine
        for entry in held.kernel.values():
            named[entry.id] = sources.Named(entry.id, origin.file, entry.text)
        for item in (*held.sections.values(), *held.rules.values()):
            named[item.id] = sources.Named(item.id, item.path or origin.file, item.digest or item.title)
    return list(named.values())


def _roles(dirs: Dirs) -> list[tuple[str, str]]:
    """The chain's own texts in order. An inherited parent goes under the role's name: it is no layer of its own."""
    parents = profile_chain.inherited(list(dirs))
    linked = {name.strip().casefold() for name in linked_profile_names()}
    names = [name for name, _ in dirs if name not in parents]
    role = next((name for name in names if name.strip().casefold() not in linked), names[0])
    found: list[tuple[str, str]] = []
    for name, path in dirs:
        file = path / "CLAUDE.md"
        text = file.read_text().strip() if file.is_file() else ""
        if text or name == role:
            marked = f"<!-- profile: {name} -->\n{text}" if text else ""
            found.append(((role if name in parents else name).removeprefix("package:"), marked))
    return found


def build(found: Sequence[Origin], dirs: Dirs) -> Compiled:
    return compile([origin.doctrine for origin in found], _roles(dirs), "claude")


def start_text(compiled: Compiled, markers: tuple[str, str]) -> str:
    header, footer = markers
    return JOINER.join([header, compiled.kernel.strip(), compiled.role.strip()]) + f"\n\n{footer}\n"


def _place(doc: doctrine.Doc, place: str, rules: Mapping[str, str]) -> str:
    if doc.id.partition("/")[2] in rules and doc.id.startswith("rule/"):
        return "path"
    if place == "front":
        return place
    return "role" if doc.group.startswith("profile/") else "demand"


def record(plan: doctrine.Plan, compiled: Compiled) -> doctrine.Plan:
    """The plan as the home records it: where each doc stands in the compiled start text, and that text's loads."""
    placed = {doc.id: _place(doc, plan.placed[doc.id], compiled.path_rules) for doc in plan.docs}
    kernel = compiled.kernel.replace(compiled.index, "", 1) if compiled.index else compiled.kernel
    parts = zip(doctrine.CLASSES, ([kernel], [compiled.role], [], [compiled.index]))
    return replace(plan, placed=placed, load={name: doctrine.measure(part) for name, part in parts})


def write(home: Path, compiled: Compiled, live: Callable[[str], str]) -> None:
    """The path rules as rule files and the trigger rows, each text passed through *live* first."""
    folder = home / RULES
    folder.mkdir()
    for name, text in compiled.path_rules.items():
        (folder / f"{name.replace('/', '-')}.md").write_text(live(text))
    table = {name: asdict(row) for name, row in compiled.triggers.items()}
    (home / TRIGGERS).write_text(json.dumps(table, indent=1, ensure_ascii=False) + "\n")
