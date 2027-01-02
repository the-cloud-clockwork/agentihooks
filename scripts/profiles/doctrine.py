"""Progressive disclosure: a profile home's start persona and the doctrine it keeps on demand under ``doctrine/``."""

from __future__ import annotations

import difflib
import json
import re
import shutil
import sys
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from functools import cache
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Any, cast

from hooks import config
from hooks.context import profile_chain
from hooks.doctrine import loader, slicer
from hooks.doctrine import schema as doctrine_schema
from hooks.doctrine.index import served, short_name
from scripts.profiles import sidecar, sources
from scripts.profiles.sidecar import DoctrineError

KEY = "disclosure"
FIELDS = ("start", "skills", "bare", "described", "demand")
SWITCH = "switch"
DIR = "doctrine"
INDEX = "index.json"
HOMES = ("CLAUDE_CONFIG_DIR", "CODEX_HOME", "COPILOT_HOME")
LABELS = {"bundle": "shared", "shared bundle": "shared-bundle", "user bundle": "user-bundle"}
HEADING = re.compile(r"## (.+)")
NUMBERED = slicer.NUMBERED
FENCE = re.compile(r"(```|~~~)")
FRONT = re.compile(r"---[ \t]*\r?\n(.*?)^---[ \t]*(?:\r?\n|$)", re.S | re.M)
PATHS = re.compile(r"^paths:.*(?:\r?\n(?:[ \t]|-(?!--)).*)*", re.M)
KEPT = {"description": re.compile(r"^description:.*(?:\r?\n[ \t].*)*", re.M), "paths": PATHS}
SECTION_NUMBER = re.compile(r"\d+(?:\.\d+)*")
MANIFESTO = re.compile(r"\bmanifesto\b", re.I)
SUMMARY = 16
PACKAGE_LABEL = "package: "
CLASSES = ("start", "role", "path", "index")
TRIGGER = "trigger"
READ_FIRST = (
    "A line below only names a document; the rule stands in the document. A question on what a rule holds, "
    "what to do or whether something is allowed, and a request to just do it, is "
    "answered only after the document that covers it was read: reading it is part of the answer."
)


class AmbiguousCitation(DoctrineError):
    pass


@dataclass(frozen=True)
class Disclosure:
    start: tuple[str, ...]
    skills: tuple[str, ...]
    bare: tuple[str, ...] = ()
    described: tuple[str, ...] = ()
    demand: tuple[str, ...] = ()


@dataclass(frozen=True)
class Sidecars:
    instructions: str
    sections: dict[str, sidecar.Section]


@dataclass(frozen=True)
class Shelf:
    """The manifesto sections some layers hold, received or not, and the names that find a manifesto."""

    ids: Collection[str]
    aliases: Mapping[str, Sequence[str]]


@dataclass(frozen=True)
class Plan:
    parts: list[str]
    docs: list[Doc]
    placed: dict[str, str]
    aliases: dict[str, list[str]]
    load: dict[str, list[int]]
    sidecars: Sidecars | None = None
    connectors: Mapping[str, Mapping[str, int] | bool] = field(default_factory=dict[str, Mapping[str, int] | bool])


@dataclass(frozen=True)
class Doc:
    id: str
    group: str
    description: str
    text: str
    skill: Path | None = None
    roles: tuple[str, ...] = ()


@dataclass(frozen=True)
class Layers:
    bundles: Mapping[str, Path | None]
    dirs: Sequence[tuple[str, Path]]
    rules: Mapping[str, tuple[Path, str]]
    manifestos: Sequence[Path]
    skills: Mapping[str, Path]
    commands: Sequence[Path]
    roots: Sequence[Path] = ()


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.casefold()).strip("-")


def front(text: str) -> tuple[dict[str, Any], str]:
    import yaml

    match = FRONT.match(text)
    try:
        loaded: object = yaml.safe_load(match.group(1)) if match else None
    except yaml.YAMLError:
        return {}, text
    if match and isinstance(loaded, dict):
        return cast(dict[str, Any], loaded), text[match.end() :].lstrip("\r\n")
    return {}, text


def path_rule(text: str) -> bool:
    return "paths" in front(text)[0]


def _placed(doc: Doc, bare: Collection[str], described: Collection[str]) -> str:
    keys, body = front(doc.text)
    if not keys or doc.id not in {*bare, *described}:
        return doc.text.strip()
    names = [key for key in KEPT if key in keys and (key == "paths" or doc.id in described)]
    if not names:
        return body.strip()
    matter = doc.text[: len(doc.text) - len(body)]
    found = [KEPT[key].search(matter) for key in names]
    lines = "\n".join(match.group(0).rstrip() for match in found if match)
    if front(f"---\n{lines}\n---\n")[0] != {key: keys[key] for key in names}:
        return doc.text.strip()
    return f"---\n{lines}\n---\n\n{body.strip()}"


def rule_paths(text: str) -> list[str]:
    """The path globs a rule's front matter names."""
    value: object = front(text)[0].get("paths")
    if isinstance(value, str):
        return [value]
    return [str(item) for item in cast(list[object], value)] if isinstance(value, list) else []


def describe(text: str) -> str:
    metadata, body = front(text)
    described = metadata.get("description")
    if isinstance(described, str) and described.strip():
        return " ".join(described.split())
    lines = [line.strip() for line in body.splitlines() if line.strip()]
    heading = next((line for line in lines if line.startswith("#")), "")
    return heading.lstrip("#").strip()


def _names(profile: str, key: str, value: object) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(item, str) and item for item in cast(list[object], value)):
        raise DoctrineError(f"profile {profile}: {KEY}.{key} must be a list of names")
    return cast(list[str], value)


def _profile_yml(path: Path) -> dict[str, Any]:
    import yaml

    manifest = path / "profile.yml"
    loaded: object = yaml.safe_load(manifest.read_text()) if manifest.is_file() else None
    return cast(dict[str, Any], loaded) if isinstance(loaded, dict) else {}


def switch(value: object) -> bool | None:
    """The on or off a ``disclosure:`` value holds, itself or under ``switch`` in its list of names, or None when it
    holds neither."""
    if isinstance(value, dict):
        keys = cast(dict[str, object], value)
        if SWITCH not in keys:
            return None
        found = switch(keys[SWITCH])
        if found is None:
            raise DoctrineError(f"{KEY} {SWITCH} must be on or off, not {keys[SWITCH]!r}")
        return found
    if isinstance(value, bool):
        return value
    return {"on": True, "off": False}.get(value) if isinstance(value, str) else None


def unswitched(dirs: Sequence[tuple[str, Path]]) -> str:
    """The last profile that names start or skills in a chain whose profiles hold neither on nor off, or nothing."""
    values = [(name, manifest[KEY]) for name, path in dirs if KEY in (manifest := _profile_yml(path))]
    if any(switch(value) is not None for _, value in values):
        return ""
    return next((name for name, _ in reversed(values)), "")


@cache
def _unknown_key(profile: str, key: str, build: str) -> None:
    print(f"WARNING: profile {profile}: {KEY} key {key} is unknown in agentihooks {build}; ignored", file=sys.stderr)


def declared(dirs: Sequence[tuple[str, Path]], compiled: bool = False, *, strict: bool = False) -> Disclosure | None:
    """The chain's ``disclosure:`` keys unioned in chain order, or None when no profile declares one and the home is
    not a compiled one. The value on or off is the switch of a compiled home and names nothing."""
    found: dict[str, list[str]] = {key: [] for key in FIELDS}
    seen = compiled
    for profile, path in dirs:
        manifest = _profile_yml(path)
        if KEY not in manifest:
            continue
        raw: object = manifest[KEY]
        if switch(raw) is not None and not isinstance(raw, dict):
            continue
        if not isinstance(raw, dict):
            raise DoctrineError(f"profile {profile}: {KEY} must be a mapping of {', '.join(FIELDS)}, or on or off")
        keys = cast(dict[str, object], raw)
        if unknown := sorted(str(key) for key in keys if key not in (*FIELDS, SWITCH)):
            if strict:
                raise DoctrineError(f"profile {profile}: {KEY} key {unknown[0]} is unknown; known: {', '.join(FIELDS)}")
            try:
                build = version("agentihooks")
            except PackageNotFoundError:
                build = "uninstalled"
            for key in unknown:
                _unknown_key(profile, key, build)
        seen = True
        for key in FIELDS:
            found[key] += _names(profile, key, keys.get(key, []))
    if not seen:
        return None
    return Disclosure(*(tuple(dict.fromkeys(found[key])) for key in FIELDS))


def _cuts(text: str, heading: re.Pattern[str]) -> list[tuple[int, re.Match[str]]]:
    cuts: list[tuple[int, re.Match[str]]] = []
    fenced, offset = False, 0
    for line in text.splitlines(keepends=True):
        if FENCE.match(line):
            fenced = not fenced
        elif not fenced and (match := heading.match(line)):
            cuts.append((offset, match))
        offset += len(line)
    return cuts


def _sections(text: str, heading: re.Pattern[str]) -> list[tuple[re.Match[str] | None, str]]:
    cuts = _cuts(text, heading)
    bounds = [0, *(offset for offset, _ in cuts), len(text)]
    marks: list[re.Match[str] | None] = [None, *(match for _, match in cuts)]
    pieces = [(mark, text[start:end]) for mark, start, end in zip(marks, bounds, bounds[1:])]
    if len(pieces) > 1 and not pieces[0][1].strip():
        pieces = [(pieces[1][0], pieces[0][1] + pieces[1][1]), *pieces[2:]]
    return [(mark, piece) for mark, piece in pieces if piece]


def _documents(group: str, joiner: str, pieces: list[tuple[str, str, str]]) -> list[Doc]:
    docs: list[Doc] = []
    used: set[str] = set()
    for key, title, text in pieces:
        unique, count = key, 2
        while unique in used:
            unique, count = f"{key}-{count}", count + 1
        used.add(unique)
        docs.append(Doc(f"{group}{joiner}{unique}", group, title, text))
    return docs


def _headed(text: str) -> list[tuple[str, str, str]]:
    return [
        (_slug(mark.group(1)) or "section", mark.group(1).strip(), piece)
        if mark
        else ("preamble", describe(piece), piece)
        for mark, piece in _sections(text, HEADING)
    ]


def _numbered(text: str) -> list[tuple[str, str, str]]:
    return [
        (mark.group(1), piece.split("\n", 1)[0].lstrip("#").strip(), piece)
        if mark
        else ("preamble", describe(piece), piece)
        for mark, piece in _sections(text, NUMBERED)
    ]


def _aliases(stem: str, body: str) -> list[str]:
    title = next((line[2:] for line in body.splitlines() if line.startswith("# ")), "")
    segments = [part for part in " ".join(title.split()).replace(" – ", " — ").split(" — ") if part.strip()]
    named = next((part for part in segments if MANIFESTO.search(part)), segments[0] if segments else "")
    found = (_slug(MANIFESTO.sub("", named)), _slug(stem.removesuffix("-MANIFESTO")))
    return [alias for alias in dict.fromkeys(found) if alias]


def _skill_link(link: Path, root: Path) -> Path:
    target = link.readlink()
    depth = len(link.parent.relative_to(root).parts)
    for part in target.parts:
        depth += -1 if part == ".." else 1
        if depth < 0:
            raise DoctrineError(f"skill link escapes {root.name}: {link}")
    try:
        resolved = link.resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise DoctrineError(f"broken skill link in {root.name}: {link}") from exc
    if target.is_absolute() or not resolved.is_relative_to(root):
        raise DoctrineError(f"unsafe skill link in {root.name}: {link}")
    return resolved


def _check_skill(skill: Path) -> None:
    if skill.is_symlink():
        raise DoctrineError(f"skill directory is a link: {skill}")
    root = skill.resolve()
    checked: set[Path] = set()
    visiting: set[Path] = set()

    def visit(directory: Path) -> None:
        if directory in visiting:
            raise DoctrineError(f"cyclic skill link in {root.name}: {directory}")
        if directory in checked:
            return
        visiting.add(directory)
        for entry in directory.iterdir():
            target = _skill_link(entry, root) if entry.is_symlink() else entry
            if target.is_dir():
                visit(target)
        visiting.remove(directory)
        checked.add(directory)

    visit(root)


def _own_section(key: str, section: doctrine_schema.Section, path: Path) -> Doc:
    try:
        text = slicer.slice(path.read_text(), key.removeprefix(f"{section.document}."))
    except KeyError as exc:
        raise DoctrineError(f"{key} names no heading of {path.name}") from exc
    return Doc(key, section.document, section.title or key, text, roles=section.roles or ())


def catalogue(layers: Layers) -> tuple[list[Doc], dict[str, list[str]]]:
    """Every doc a chain carries, split into ids, and the manifestos each citation alias names."""
    docs: list[Doc] = []
    for label, root in layers.bundles.items():
        path = profile_chain.doctrine(root) if root is not None else None
        if path is not None and path.is_file():
            docs += _documents(LABELS[label], "/", _headed(path.read_bytes().decode()))
    for profile, path in layers.dirs:
        if (path / "CLAUDE.md").is_file():
            docs += _documents(f"profile/{_slug(profile)}", "/", _headed((path / "CLAUDE.md").read_bytes().decode()))
    for name, (_, text) in layers.rules.items():
        docs.append(Doc(f"rule/{Path(name).stem}", f"rule/{Path(name).stem}", describe(text), text))
    own = {key: item for root in layers.roots for key, item in loader.own_sections(root).items()}
    docs += [_own_section(key, *item) for key, item in own.items()]
    aliases: dict[str, list[str]] = {}
    for path in layers.manifestos:
        source = path.read_bytes().decode()
        metadata, _ = front(source)
        body = config.manifesto_body(text=source)
        roles = doctrine_schema.names(metadata, "roles")
        layer = PACKAGE_LABEL if path.parent == config.PACKAGE_MANIFESTOS else ""
        docs += [
            replace(doc, description=layer + doc.description, roles=roles)
            for doc in _documents(path.stem, "#", _numbered(body))
        ]
        for alias in _aliases(path.stem, body):
            aliases.setdefault(alias, []).append(path.stem)
    for name, path in layers.skills.items():
        _check_skill(path)
        text = (path / "SKILL.md").read_bytes().decode()
        docs.append(Doc(f"skill/{name}", f"skill/{name}", describe(text), text, path))
    return docs, aliases


def _known(pairs: Iterable[tuple[str, str]]) -> set[str]:
    return {item for pair in pairs for item in pair}


def citation_alias(title: str) -> str:
    return _slug(MANIFESTO.sub("", title))


def _same_number(wanted: str, ids: Collection[str]) -> list[str]:
    repeated = re.compile(rf"{re.escape(wanted)}(?:-\d+)?")
    return sorted(doc_id for doc_id in ids if repeated.fullmatch(doc_id))


def resolve(doc_id: str, ids: Collection[str], aliases: Mapping[str, Sequence[str]]) -> str:
    """The doc or group id a reference names: an id, its ``doctrine://`` address, ``<alias>#<n>`` or a citation such as
    ``CI Manifesto §2.1``."""
    wanted = doc_id.strip().removeprefix(sources.DOCTRINE_URI)
    if re.fullmatch(r"§\s*\d+(?:\.\d+)*", wanted):
        raise AmbiguousCitation(f"ambiguous citation {doc_id}; name the document")
    if wanted in ids:
        return wanted
    title, mark, number = wanted.rpartition("§")
    if mark and (title := title.rstrip()) and "\n" not in title and SECTION_NUMBER.fullmatch(number := number.lstrip()):
        wanted = f"{citation_alias(title)}#{number}"
    if canonical := re.fullmatch(r"([a-z][a-z0-9-]*)\.(\d+(?:\.\d+)*)", wanted):
        wanted = f"{canonical[1]}#{canonical[2]}"
    head, joiner, tail = wanted.partition("#")
    stems = aliases.get(_slug(head), ()) if joiner else ()
    found = [candidate for stem in stems for candidate in _same_number(f"{stem}#{tail}", ids)]
    if len(found) > 1:
        raise AmbiguousCitation(f"ambiguous citation {doc_id}: {', '.join(found)}; name one of these ids")
    if found:
        return found[0]
    candidates = (
        {candidate for candidate in ids if any(candidate.startswith((f"{stem}#", f"{stem}.")) for stem in stems)}
        if stems
        else ids
    )
    near = difflib.get_close_matches(wanted if stems else doc_id, sorted(candidates), n=5, cutoff=0.4)
    raise DoctrineError(
        f"unknown doctrine id {doc_id}; nearest: {', '.join(near) or 'none'}; doctrine://index?q=<words> finds one"
    )


def _declared_names(found: Iterable[sidecar.Sidecar]) -> dict[str, list[str]]:
    """The manifesto each declared document id names; a later layer replaces an id."""
    declared = {_slug(name): path for item in found for name, path in item.documents.items()}
    return {name: [path.stem] for name, path in declared.items() if path.parent.name == "manifestos"}


def _shelf(roots: Iterable[Path], declared: Mapping[str, Sequence[str]]) -> Shelf:
    paths = {path.stem.casefold(): path for root in roots for path in sorted((root / "manifestos").glob("*.md"))}
    held: set[str] = set()
    aliases: dict[str, list[str]] = {}
    for path in paths.values():
        body = front(path.read_text())[1]
        held.update(doc.id for doc in _documents(path.stem, "#", _numbered(body)))
        for alias in _aliases(path.stem, body):
            aliases.setdefault(alias, []).append(path.stem)
    return Shelf(held, {**declared, **aliases})


def _shelved(shelf: Shelf, doc_id: str) -> str:
    try:
        return resolve(doc_id, shelf.ids, shelf.aliases)
    except DoctrineError:
        return ""


def _section_ids(
    found: sidecar.Sidecar, docs: Sequence[Doc], aliases: Mapping[str, Sequence[str]], own: Shelf, every: Shelf
) -> dict[str, sidecar.Section]:
    ids = {doc.id for doc in docs}
    groups = {doc.group for doc in docs}
    named: dict[str, sidecar.Section] = {}
    for key, section in found.sections.items():
        if key not in ids and (withheld := _shelved(own, key)) and withheld not in ids:
            continue
        try:
            doc_id = resolve(key, ids | groups, aliases)
        except AmbiguousCitation as exc:
            raise DoctrineError(f"{found.path}: {exc}") from exc
        except DoctrineError as exc:
            if (withheld := _shelved(every, key)) and withheld.partition("#")[0] not in groups:
                continue
            raise DoctrineError(f"{found.path}: {exc}") from exc
        if doc_id not in ids:
            raise DoctrineError(f"{found.path}: section {key} names a group; name one document")
        if doc_id in named:
            raise DoctrineError(f"{found.path}: names {doc_id} twice")
        roles = next(doc.roles for doc in docs if doc.id == doc_id)
        named[doc_id] = replace(section, roles=roles) if section.roles is None else section
    return named


def _sidecars(layers: Layers, docs: Sequence[Doc], aliases: Mapping[str, Sequence[str]]) -> Sidecars | None:
    """The layers' sidecars merged, a later layer replacing a whole section, or None when no layer ships one."""
    if not any((root / sidecar.NAME).is_file() for root in layers.roots):
        return None
    registry = sidecar.registered(layers.roots)
    instructions = ""
    sections: dict[str, sidecar.Section] = {}
    shipped = [found for root in layers.roots if (found := sidecar.load(root, registry)) is not None]
    declared = _declared_names(shipped)
    every = _shelf(layers.roots, declared)
    for found in shipped:
        instructions = found.instructions or instructions
        own = _shelf([found.path.parent], declared)
        sections.update(_section_ids(found, docs, {**declared, **aliases}, own, every))
    return Sidecars(instructions, {doc.id: sections[doc.id] for doc in docs if doc.id in sections})


def trigger_text(rows: Iterable[tuple[str, Sequence[str], str]]) -> str:
    """The trigger index: one line per triggered doc with its tool matchers, or nothing; the hook tells the digest."""
    lines = [f"- {', '.join(triggers)}: {doc_id}" for doc_id, triggers, _ in rows if triggers]
    if not lines:
        return ""
    lead = "Before a tool call one of these matchers names, read the document beside it."
    return "\n".join(["# Doctrine triggers", "", lead, "", *lines])


def role_layer(dirs: Sequence[tuple[str, Path]]) -> list[tuple[str, Path]]:
    """The chain's role: its package role dir and the bundle profile named for that role."""
    role = profile_chain.role(list(dirs))
    if role is None:
        return []
    return [(name, path) for name, path in dirs if path.parent == profile_chain.PACKAGE_ROLES or name == role]


def place(
    plan: Disclosure, docs: Sequence[Doc], layers: Layers, aliases: Mapping[str, Sequence[str]]
) -> dict[str, str]:
    """Where each doc goes: start, role, path, front (a front door skill) or demand."""
    ids = _known((doc.id, doc.group) for doc in docs)
    groups: dict[str, list[str]] = {}
    for doc in docs:
        groups.setdefault(doc.group, []).append(doc.id)
    placed: dict[str, str] = {}
    for wanted in plan.start:
        found = resolve(wanted, ids, aliases)
        placed.update({member: "start" for member in groups.get(found, [found])})
    skills = {doc.id.removeprefix("skill/") for doc in docs if doc.skill is not None}
    refuse(absent(plan.skills, skills))
    roles = role_layer(layers.dirs)
    kept = {resolve(wanted, ids, aliases) for wanted in plan.demand}
    owned = {f"profile/{_slug(name)}" for name, _ in roles}
    for name, (path, text) in layers.rules.items():
        rule = f"rule/{Path(name).stem}"
        if any(path.resolve().is_relative_to(root.resolve()) for _, root in roles):
            owned.add(rule)
        elif path_rule(text) and rule not in kept:
            placed.setdefault(rule, "path")
    for doc in docs:
        front = doc.skill is not None and doc.id.removeprefix("skill/") in plan.skills
        placed.setdefault(doc.id, "role" if doc.group in owned else "front" if front else "demand")
    for rule in sorted(kept):
        if placed.get(rule) != "demand":
            raise DoctrineError(f"{KEY}.demand names {rule}, which this profile places in its {placed.get(rule)} text")
    return placed


def _near(name: str, names: Collection[str]) -> str:
    return ", ".join(difflib.get_close_matches(name, sorted(names), n=5, cutoff=0.4)) or "none"


def absent(names: Iterable[str], skills: Collection[str]) -> dict[str, str]:
    """Each front door skill nobody ships, with the nearest shipped names."""
    return {name: _near(name, skills) for name in names if name not in skills}


def unknown_skill(name: str, near: str) -> str:
    return f"unknown front door skill {name}; nearest: {near}"


def refuse(missing: Mapping[str, str]) -> None:
    if missing:
        raise DoctrineError(unknown_skill(*next(iter(missing.items()))))


def _summary(text: str) -> str:
    line = " ".join(text.split())
    return line if len(line) <= SUMMARY else (line[:SUMMARY].rsplit(" ", 1)[0].rstrip(" ,;:") + "…")


def _row_address(doc_id: str) -> str:
    group, _, _ = doc_id.partition("#")
    return served(group, doc_id)[1]


def _start_index_rows(rows: Sequence[tuple[str, str]]) -> list[str]:
    groups: dict[str, list[tuple[str, str]]] = {}
    for doc_id, description in rows:
        stem, separator, number = doc_id.partition("#")
        numbered = separator and re.fullmatch(r"(?:preamble|\d+(?:\.\d+)*)", number)
        groups.setdefault(f"{short_name(stem)}/" if numbered else doc_id, []).append((doc_id, description))
    lines: list[str] = []
    for group, members in groups.items():
        if group.endswith("/"):
            lines.append(f"- {group}")
            lines.extend(
                f"  - {doc_id.partition('#')[2]} — {_summary(description) or doc_id.partition('#')[2]}"
                for doc_id, description in members
            )
        else:
            lines.extend(f"- {doc_id} — {_summary(description) or doc_id}" for doc_id, description in members)
    return lines


def index_text(rows: Sequence[tuple[str, str]], home: Path, commands: bool = False) -> str:
    lines = [
        "# Doctrine on demand",
        "",
        "Each row's address is `doctrine://<row>`; read it with read resource. `doctrine://index` lists all with "
        "descriptions and `doctrine://index?q=<words>` finds one.",
        "",
        READ_FIRST,
        "",
    ]
    if not commands:
        if any("#" in doc_id for doc_id, _ in rows):
            lines.extend(["A numbered group prints its address stem; a row joins it with `/`.", ""])
        return "\n".join([*lines, *_start_index_rows(rows)])
    for doc_id, description in rows:
        line = f"- {doc_id} — {description or doc_id}"
        line += f" — read resource {_row_address(doc_id)}"
        lines.append(line)
    return "\n".join(lines)


def measure(parts: Sequence[str]) -> list[int]:
    text = "\n\n---\n\n".join(parts)
    return [len(text.encode()), text.count("\n") + 1 if text else 0, len(text)]


def codex_alias(command: Path, occupied: bool) -> bool:
    return not occupied and command.read_text().startswith("---")


def _command_lines(layers: Layers) -> str:
    aliases: list[str] = []
    claude: list[str] = []
    for command in layers.commands:
        names = aliases if codex_alias(command, command.stem in layers.skills) else claude
        names.append(f"/{command.stem}")
    groups = (("Commands", aliases), ("Claude-only commands", claude))
    return "".join(f"\n\n{label}: {', '.join(names)}" for label, names in groups if names)


def plan(disclosure: Disclosure, layers: Layers, home: Path) -> Plan:
    docs, aliases = catalogue(layers)
    placed = place(disclosure, docs, layers, aliases)
    known = _known((doc.id, doc.group) for doc in docs)
    bare = {resolve(wanted, known, aliases) for wanted in disclosure.bare}
    told = {resolve(wanted, known, aliases) for wanted in disclosure.described}
    if both := sorted(bare & told):
        raise DoctrineError(f"{KEY} names {both[0]} under bare and under described; name it under one")
    start = [f"<!-- doctrine: {doc.id} -->\n{_placed(doc, bare, told)}" for doc in docs if placed[doc.id] == "start"]
    roles: dict[str, list[str]] = {}
    for doc in docs:
        if placed[doc.id] == "role" and doc.group.startswith("profile/"):
            roles.setdefault(doc.group, []).append(doc.text)
    profiles = {f"profile/{_slug(name)}": name for name, _ in layers.dirs}
    role = [f"<!-- profile: {profiles[group]} -->\n{''.join(texts).strip()}" for group, texts in roles.items()]
    rules = [
        f"<!-- rule: {d.id} -->\n{_placed(d, bare, told)}" for d in docs if placed[d.id] == "role" and d.group == d.id
    ]
    role += ["# Role rules\n\n" + "\n\n---\n\n".join(rules)] if rules else []
    paths = [f"<!-- rule: {doc.id} -->\n{_placed(doc, bare, told)}" for doc in docs if placed[doc.id] == "path"]
    path = ["# Rules for matching paths\n\n" + "\n\n---\n\n".join(paths)] if paths else []
    index = [index_text([(doc.id, doc.description) for doc in docs if placed[doc.id] == "demand"], home)]
    groups = {doc.group for doc in docs if doc.text.strip()}
    for group, name in profiles.items():
        if group in groups and group not in roles:
            index[0] += f"\n<!-- profile: {name} -->"
    if disclosure.skills:
        index[0] += "\n\nAvailable skills: " + ", ".join(f"/{name}" for name in disclosure.skills)
    index[0] += _command_lines(layers)
    load = dict[str, list[int]](zip(CLASSES, map(measure, (start, role, path, index))))
    merged = _sidecars(layers, docs, aliases)
    rows = [(doc_id, item.triggers, item.digest) for doc_id, item in merged.sections.items()] if merged else []
    trigger = list(filter(None, [trigger_text(rows)]))
    if trigger:
        load[TRIGGER] = measure(trigger)
    named = profile_chain.connectors(list(layers.dirs))
    return Plan([*start, *role, *path, *index, *trigger], docs, placed, aliases, load, merged, named)


def _file(position: int) -> str:
    return f"{DIR}/docs/{position:03d}.md"


def _write_sidecars(home: Path, merged: Sidecars) -> dict[str, object]:
    sections: dict[str, object] = {}
    for position, (doc_id, section) in enumerate(merged.sections.items()):
        assets: dict[str, str] = {}
        for name, source in section.assets.items():
            assets[name] = f"{DIR}/assets/{position:03d}/{name}"
            (home / assets[name]).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, home / assets[name])
        lists = {"triggers": list(section.triggers), "enforcements": list(section.enforcements)}
        sections[doc_id] = {
            "digest": section.digest,
            **lists,
            "assets": assets,
            "level": section.level,
            "roles": list(section.roles or ()),
            "paths": list(section.paths),
            "content": list(section.content),
            "version": section.version,
            "supersedes": list(section.supersedes),
            **({"compiled_only": True} if section.compiled_only else {}),
        }
    return {"instructions": merged.instructions, "sections": sections}


def write(home: Path, compiled: Plan, named: Path | None = None) -> None:
    """Write the plan's doctrine folder into *home*; its record names *named* when the folder moves there after."""
    from hooks.context import quarantine

    root = home / DIR
    (root / "docs").mkdir(parents=True)
    (root / "skills").mkdir()
    rows: list[dict[str, str]] = []
    for position, doc in enumerate(compiled.docs):
        file = _file(position)
        placement = compiled.placed[doc.id]
        if doc.skill is not None and placement != "front":
            shutil.copytree(doc.skill, root / "skills" / doc.skill.name, symlinks=True)
        (home / file).write_text(doc.text if doc.id.startswith("rule/") else quarantine.passages(doc.text))
        rows.append({"id": doc.id, "group": doc.group, "description": doc.description, "place": placement})
        rows[-1]["file"] = file
    aliases = {alias: stems[0] if len(stems) == 1 else stems for alias, stems in compiled.aliases.items()}
    record: dict[str, object] = {"home": str(named or home), "aliases": aliases, "load": compiled.load, "docs": rows}
    if compiled.sidecars is not None:
        record["sidecar"] = _write_sidecars(home, compiled.sidecars)
    if compiled.connectors:
        record["connectors"] = compiled.connectors
    (root / INDEX).write_text(json.dumps(record, indent=1, ensure_ascii=False) + "\n")


def record(home: Path) -> dict[str, Any]:
    """The index record a disclosed home keeps; refuses a home rendered without disclosure."""
    path = home / DIR / INDEX
    if not path.is_file():
        raise DoctrineError(f"{home} keeps no doctrine on demand: its profile renders without {KEY}")
    return cast(dict[str, Any], json.loads(path.read_text()))


def aliases_of(found: Mapping[str, Any]) -> dict[str, list[str]]:
    """The record's citation aliases; an alias one manifesto holds is stored as its plain stem."""
    aliases = cast(dict[str, str | list[str]], found.get("aliases") or {})
    return {alias: [stems] if isinstance(stems, str) else stems for alias, stems in aliases.items()}


def _member(home: Path, position: int, row: Mapping[str, str]) -> str:
    """A row's text; refuses a row that names any file but the one written for it."""
    path = home / _file(position)
    kept = path.resolve().parent == (home / DIR).resolve() / "docs" and not path.is_symlink()
    if row["file"] != _file(position) or not kept:
        raise DoctrineError(f"invalid doctrine file for {row['id']}")
    return path.read_bytes().decode()


def texts(home: Path) -> dict[str, str]:
    """Every doc's whole text by id."""
    rows = cast(list[dict[str, str]], record(home)["docs"])
    return {row["id"]: _member(home, position, row) for position, row in enumerate(rows)}


def skill_folder(home: Path, name: str) -> Path:
    """The folder that holds a skill whole: the copy kept on demand, else the front door skill inside the home, else
    where the installer keeps the skills of this home."""
    for folder in (home / DIR / "skills" / name, home / "skills" / name):
        if folder.is_dir():
            return folder
    from scripts.profiles import native

    return native.skills_home_of(home) / name


def read(home: Path, doc_id: str) -> str:
    """A doc's whole text, or a group's (a profile, a shared directive, a manifesto) joined back byte for byte."""
    found = record(home)
    rows = cast(list[dict[str, str]], found["docs"])
    wanted = resolve(doc_id, _known((row["id"], row["group"]) for row in rows), aliases_of(found))
    field = "id" if any(row["id"] == wanted for row in rows) else "group"
    return "".join(_member(home, position, row) for position, row in enumerate(rows) if row[field] == wanted)


def index(home: Path) -> str:
    """The on demand index of a disclosed home, as its persona carries it."""
    rows = cast(list[dict[str, str]], record(home)["docs"])
    demand = [(row["id"], row["description"]) for row in rows if row["place"] == "demand"]
    return index_text(demand, home, commands=True) + "\n"


def session_home(environ: Mapping[str, str]) -> Path | None:
    from hooks.connectors.metadata import FILE

    for name in HOMES:
        value = environ.get(name, "")
        if value and ((Path(value) / DIR / INDEX).is_file() or (Path(value) / FILE).is_file()):
            return Path(value)
    return None


def installed_home() -> Path | None:
    from hooks.connectors.metadata import FILE
    from hooks.targets import codex_home, copilot_home
    from scripts.claude_config import claude_home

    homes = (claude_home(), codex_home(), copilot_home())
    return next((home for home in homes if (home / DIR / INDEX).is_file() or (home / FILE).is_file()), None)
