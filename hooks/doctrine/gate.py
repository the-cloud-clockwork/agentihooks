"""The drift gate: what a doctrine says about its layers that the layers no longer hold."""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING

from hooks import config
from hooks.context import guards_registry, tool_matcher
from hooks.doctrine import budget, index, slicer
from hooks.doctrine.layers import PACKAGE_FEATURES_DIR, Layer
from hooks.doctrine.schema import Doctrine, DoctrineError, Section

if TYPE_CHECKING:
    from scripts.profiles.doctrine import Doc

RUN = 240
BLOCK = RUN // 2
NUMBERED = re.compile(r"^(\d+(?:\.\d+)*)\.?\s+")
TITLED = re.compile(r"^#{1,6} (.+)$", re.M)
FENCED = re.compile(r"^(```|~~~).*?^\1[^\n]*$", re.S | re.M)
CITED = re.compile(
    r"(?:((?:[A-Z][\w-]*\s+)*(?:Manifesto|Addendum)|`[^`\n]+`)\s+)?§\s*\d+(?:\.\d+)*"
    r"(?:\s*(?:,|and|or|to)\s*§\s*\d+(?:\.\d+)*)*"
)
CITED_NUMBER = re.compile(r"§\s*(\d+(?:\.\d+)*)")
DEVELOPMENT_MANIFESTO = "Development Manifesto"


@dataclass(frozen=True)
class Finding:
    kind: str
    where: str
    message: str
    soft: bool = False


@dataclass(frozen=True)
class Compiled:
    """What a session loads at start by output, ``role:<name>`` for one role of many, and the sections on demand.
    ``recorded`` names the live orders each record of the operator's orders may repeat."""

    outputs: Mapping[str, str]
    requests: Mapping[str, str]
    skills: frozenset[str] = frozenset()
    uncompiled: bool = False
    recorded: Mapping[str, Sequence[str]] = field(default_factory=dict[str, Sequence[str]])


@dataclass(frozen=True)
class Source:
    id: str
    title: str
    text: str


@dataclass(frozen=True)
class Catalogue:
    docs: Mapping[str, Doc]
    ids: frozenset[str]
    aliases: Mapping[str, Sequence[str]]
    sources: Mapping[str, Source] = field(default_factory=dict[str, Source])


def _entries(doctrine: Doctrine) -> dict[str, Section]:
    return {**doctrine.sections, **doctrine.rules}


def catalogue(layers: Sequence[Layer]) -> Catalogue:
    """Every document the layers hold, by the id a rendered home gives it."""
    from scripts.profiles import doctrine

    rules: dict[str, tuple[Path, str]] = {}
    manifestos: dict[str, Path] = {}
    skills: dict[str, Path] = {}
    for root in (path for layer in layers for path in (layer.root, layer.root / ".claude")):
        rules |= {path.name: (path, path.read_text()) for path in _documents(root / "rules")}
        folder = config.PACKAGE_MANIFESTOS if root == PACKAGE_FEATURES_DIR else root / "manifestos"
        manifestos |= {path.stem: path for path in _documents(folder)}
        skills |= {path.parent.name: path.parent for path in sorted((root / "skills").glob("*/SKILL.md"))}
    bundles = {layer.name: layer.root for layer in layers if layer.name in doctrine.LABELS}
    dirs = [(layer.name, layer.root) for layer in layers if layer.name not in {*doctrine.LABELS, "package"}]
    docs, aliases = doctrine.catalogue(doctrine.Layers(bundles, dirs, rules, [*manifestos.values()], skills, ()))
    ids = frozenset(name for doc in docs for name in (doc.id, doc.group))
    return Catalogue({doc.id: doc for doc in docs}, ids, aliases)


def _documents(folder: Path) -> list[Path]:
    return [path for path in sorted(folder.glob("*.md")) if path.name != "README.md"]


def _heading(text: str) -> str:
    found = TITLED.search(text)
    return found[1].strip() if found else ""


def _numbered(key: str, section: Section, doctrine: Doctrine) -> Source | None:
    """The numbered heading of the declared document a section belongs to, None when no document file holds it."""
    owners = sorted((name for name in doctrine.documents if key.startswith(f"{name}.")), key=len)
    owner = section.document or next(reversed(owners), "")
    path = doctrine.documents[owner].path if owner in doctrine.documents else None
    if path is None:
        return None
    number = key.removeprefix(f"{owner}.")
    part = next((part for part in slicer.sections(path.read_text()) if part.number == number), None)
    if part is None:
        raise DoctrineError(f"{key} names no heading of {path.name}")
    return Source(key, f"{number} {part.title}", part.text)


def source(key: str, section: Section, doctrine: Doctrine, held: Catalogue) -> Source:
    from scripts.profiles import doctrine as profiles

    if section.path is not None:
        text = section.path.read_text()
        titles = TITLED.findall(text)
        if section.heading and section.heading not in titles:
            raise DoctrineError(f"{key} names no heading of {section.path.name}: {section.heading}")
        return Source(key, section.heading or _heading(text), text)
    if (numbered := _numbered(key, section, doctrine)) is not None:
        return numbered
    try:
        found = profiles.resolve(key, held.ids, held.aliases)
    except DoctrineError as exc:
        raise DoctrineError(f"{key} names no heading: {exc}") from exc
    if found not in held.docs:
        raise DoctrineError(f"{key} names no heading: it names the whole of {found}")
    return Source(found, _heading(held.docs[found].text), held.docs[found].text)


def _headings(doctrine: Doctrine, held: Catalogue) -> tuple[dict[str, Source], list[Finding]]:
    sources: dict[str, Source] = {}
    findings: list[Finding] = []
    for key, section in _entries(doctrine).items():
        try:
            sources[key] = found = source(key, section, doctrine, held)
        except DoctrineError as exc:
            findings.append(Finding("heading", key, str(exc)))
            continue
        heading = NUMBERED.sub(r"\1 ", found.title)
        titles = ("", heading, NUMBERED.sub("", found.title))
        if NUMBERED.sub(r"\1 ", section.title) not in titles:
            findings.append(Finding("heading", key, f"{key} is titled {section.title}; its heading is {heading}"))
    return sources, findings


def _described(doctrine: Doctrine) -> set[str]:
    """The documents a layer other than the package declares or describes a section of."""
    entries = _entries(doctrine).items()
    own = {index.owner(key, doctrine.documents, entry.document) for key, entry in entries if entry.layer != "package"}
    return {name for name, document in doctrine.documents.items() if document.layer != "package" or name in own}


def _coverage(doctrine: Doctrine, held: Catalogue, layers: Sequence[Layer]) -> list[Finding]:
    if not any(layer.name == "bundle" for layer in layers):
        return []
    hard = _described(doctrine) - {"dev", "delivery"}
    findings: list[Finding] = []
    for name, document in doctrine.documents.items():
        if document.path is None:
            continue
        for part in slicer.sections(document.path.read_text()):
            key = f"{name}.{part.number}"
            if key not in held.sources:
                message = f"{key} has no doctrine section: {part.title}"
                findings.append(Finding("coverage", key, message, name not in hard))
    return findings


def check_glob(pattern: str) -> None:
    """ValueError when a path trigger is no glob of a path inside a repository."""
    parts = pattern.split("/")
    if not pattern.strip() or "" in parts or {".", ".."} & set(parts):
        raise ValueError("not a path inside a repository")
    if any("**" in part and part != "**" for part in parts):
        raise ValueError("** stands beside other text")
    bare = re.sub(r"\[!?\]?[^\]/]*\]", "", pattern)
    if "[" in bare or "]" in bare or re.search(r"[{}]", re.sub(r"\{[^{}]*\}", "", bare)):
        raise ValueError("a bracket stands alone")


def _triggers(doctrine: Doctrine, held: Catalogue) -> Iterator[Finding]:
    from scripts.profiles.doctrine import rule_paths

    checks = {"trigger": tool_matcher.parse, "path": check_glob, "content": re.compile}
    entries = _entries(doctrine).items()
    named = [(key, "trigger", token) for key, section in entries for token in section.triggers]
    named += [(key, "path", token) for key, section in entries for token in section.paths]
    named += [(key, "content", token) for key, section in entries for token in section.content]
    rules = {key: doc.text for key, doc in held.docs.items() if key.startswith("rule/")}
    named += [(key, "path", token) for key, text in rules.items() for token in rule_paths(text)]
    for key, kind, token in named:
        try:
            checks[kind](token)
        except (ValueError, re.error) as exc:
            yield Finding(kind, key, f"{key} has the broken {kind} {token}: {exc}")


def _enforcements(doctrine: Doctrine, layers: Sequence[Layer], held: Catalogue) -> Iterator[Finding]:
    known = guards_registry.known(layer.root for layer in layers)
    for key, section in _entries(doctrine).items():
        shown = held.sources[key].id if key in held.sources else key
        for name in section.enforcements:
            if name not in known:
                yield Finding("enforcement", key, f"{shown} names the enforcement {name}, which no layer has")


def _over(kind: str, where: str, label: str, text: str, found: str = "budget") -> Iterator[Finding]:
    if over := budget.measure(kind, text):
        message = f"{label} holds {over.actual} characters, over {over.limit}"
        yield Finding(found, where, message, soft=kind == "section_soft")


def _budgets(doctrine: Doctrine, compiled: Compiled, front: Iterable[str], held: Catalogue) -> Iterator[Finding]:
    from scripts.profiles.doctrine import describe

    for key, section in _entries(doctrine).items():
        yield from _over("digest", key, f"the digest of {key}", section.digest, "digest")
    for name, text in compiled.outputs.items():
        kind = name.partition(":")[0]
        note = compiled.uncompiled and kind in ("kernel", "role")
        yield from (replace(found, soft=note) for found in _over(kind, name, f"the {name} output", text))
    yield from _over("instructions", "instructions", "the instructions text", doctrine.instructions)
    head = doctrine.instructions.split("\n\n", 1)[0]
    yield from _over("instructions_head", "instructions", "the opening of the instructions text", head)
    for name in front:
        if (doc := held.docs.get(f"skill/{name}")) is not None:
            yield from _over("skill_description", doc.id, f"the description of {doc.id}", describe(doc.text))
    for key, text in compiled.requests.items():
        if not key.startswith("skill/"):
            yield from _over("section_soft", key, f"the section {key}", text)


def _plain(text: str) -> str:
    return " ".join(text.casefold().split())


def _longest(text: str, index: Mapping[str, list[tuple[str, int]]], outputs: Mapping[str, str]) -> dict[str, str]:
    """The longest run of at least RUN characters *text* shares with each output."""
    best: dict[str, str] = {}
    covered: dict[str, int] = {}
    for place in range(len(text) - BLOCK + 1):
        found = index.get(text[place : place + BLOCK], ())
        for name, start in [(name, start) for name, start in found if covered.get(name, 0) < place + BLOCK]:
            output, before, after = outputs[name], 0, BLOCK
            while before < min(start, place) and output[start - before - 1] == text[place - before - 1]:
                before += 1
            while output[start + after : start + after + 1] == text[place + after : place + after + 1] != "":
                after += 1
            if before + after >= RUN:
                covered[name] = max(covered.get(name, 0), place + after)
                best[name] = max(best.get(name, ""), text[place - before : place + after], key=len)
    return best


def _duplicate_index(outputs: Mapping[str, str]) -> dict[str, list[tuple[str, int]]]:
    index: dict[str, list[tuple[str, int]]] = {}
    for name, text in outputs.items():
        for start in range(0, len(text) - BLOCK + 1, BLOCK):
            index.setdefault(text[start : start + BLOCK], []).append((name, start))
    return index


def _mask_digests(text: str, digests: Sequence[str]) -> str:
    for digest in digests:
        text = text.replace(digest, "\0")
    return text


def _kernel_sources(doctrine: Doctrine, floors: Mapping[str, str]) -> dict[str, str]:
    entries = {index.canonical(key): section for key, section in _entries(doctrine).items()}
    kernel = {index.canonical(key): entry for key, entry in doctrine.kernel.items()}
    sources: dict[str, str] = {}
    for key, text in floors.items():
        name = index.canonical(key)
        entry, section = kernel[name], entries.get(name)
        if section is None or entry.path is None or entry.text:
            continue
        if section.path is not None and section.path.resolve() != entry.path.resolve():
            continue
        if section.heading and section.heading != entry.heading:
            continue
        sources[name] = _plain(text)
    return sources


def _short_source_copies(key: str, source: str, compiled: Compiled) -> Iterator[Finding]:
    if len(source) >= RUN:
        return
    for name, text in compiled.outputs.items():
        if name != "kernel" and source in _plain(text):
            yield Finding("duplicate", key, f"the {name} output also loads the whole kernel source {key}")


def _shared(
    text: str, locations: Mapping[str, list[tuple[str, int]]], outputs: Mapping[str, str], orders: Sequence[str]
) -> Iterator[tuple[str, str, bool]]:
    """Each run *text* shares with an output, and whether it is part of one of *orders*. Those are taken out of the
    text first, so a longer one hides no other run."""
    live = [_plain(words) for words in orders]
    while shared := _longest(text, locations, outputs):
        quoted = {name: run for name, run in shared.items() if any(run.strip() in words for words in live)}
        yield from ((name, run, True) for name, run in quoted.items())
        if not quoted:
            yield from ((name, run, False) for name, run in shared.items())
            return
        for run in quoted.values():
            text = text.replace(run, "\0")


def _duplicates(doctrine: Doctrine, compiled: Compiled, floors: Mapping[str, str]) -> Iterator[Finding]:
    digests = sorted(
        filter(None, (_plain(section.digest) for section in _entries(doctrine).values())), key=len, reverse=True
    )
    outputs = {name: _mask_digests(_plain(text), digests) for name, text in compiled.outputs.items()}
    indexed = _duplicate_index(outputs)
    sources = _kernel_sources(doctrine, floors)
    kernel = _plain(compiled.outputs.get("kernel", ""))
    for key, request in compiled.requests.items():
        compared, locations = outputs, indexed
        text = _plain(request)
        source = sources.get(index.canonical(key), "")
        if source and source in text:
            yield from _short_source_copies(key, source, compiled)
            if kernel.count(source) != 1:
                yield Finding("duplicate", key, f"the kernel must hold {key} unchanged exactly once")
            else:
                compared = outputs | {"kernel": _mask_digests(kernel.replace(source, "\0", 1), digests)}
                locations = _duplicate_index(compared)
        for name, run, quoted in _shared(text, locations, compared, compiled.recorded.get(key, ())):
            message = f"the {name} output and {key} share {len(run)} characters: {run[:60].strip()}"
            yield Finding("duplicate", key, message, soft=quoted or key.startswith("skill/"))


def _front(doctrine: Doctrine, layers: Sequence[Layer]) -> tuple[str, ...]:
    from scripts.profiles.doctrine import declared

    named = declared([(layer.name, layer.root) for layer in layers])
    return tuple(dict.fromkeys((*doctrine.front_door.skills, *(named.skills if named else ()))))


def _front_door(front: Iterable[str], held: Catalogue, compiled: Compiled) -> Iterator[Finding]:
    from scripts.profiles.doctrine import absent, unknown_skill

    skills = {key.removeprefix("skill/") for key in held.docs if key.startswith("skill/")} | compiled.skills
    for name, near in absent(front, skills).items():
        yield Finding("front_door", name, unknown_skill(name, near))


def _templates(doctrine: Doctrine) -> Iterator[Finding]:
    for name, template in doctrine.templates.items():
        if not template.path.is_file():
            yield Finding("template", name, f"the template {name} names the missing file {template.path.name}")
    front, held = doctrine.front_door, (doctrine.templates, doctrine.kernel, _entries(doctrine))
    for names, known, word in zip((front.templates, front.kernel, front.rules), held, ("template", "kernel", "rule")):
        for name in names:
            if name not in known:
                kind = "template" if word == "template" else "front_door"
                yield Finding(kind, name, f"the front door names the {word} {name}, which no layer has")


def _ambiguity(title: str, number: str, held: Catalogue) -> str:
    """Why a citation names no single document, or nothing."""
    from scripts.profiles import doctrine as profiles

    if title.startswith("`"):
        return ""
    bare = not profiles.citation_alias(title)
    named = DEVELOPMENT_MANIFESTO if bare else title
    words = named.split()
    phrases = [" ".join(words[start:]) for start in range(len(words))]
    cited = next((phrase for phrase in phrases if profiles.citation_alias(phrase) in held.aliases), named)
    try:
        profiles.resolve(f"{cited} §{number}", held.ids, held.aliases)
    except profiles.AmbiguousCitation as exc:
        return f"has an {exc}"
    except DoctrineError:
        return f"cites §{number}, which the {DEVELOPMENT_MANIFESTO} does not hold" if bare else ""
    return ""


def _citations(layers: Sequence[Layer], held: Catalogue) -> Iterator[Finding]:
    from scripts.profiles.doctrine import LABELS

    for layer in layers:
        if layer.name in {*LABELS, "package"}:
            continue
        path = layer.root / "CLAUDE.md"
        prose = FENCED.sub("", path.read_text()) if path.is_file() else ""
        cited = [(found[1] or "", part) for found in CITED.finditer(prose) for part in CITED_NUMBER.findall(found[0])]
        for title, number in dict.fromkeys(cited):
            if fault := _ambiguity(title, number, held):
                yield Finding("citation", f"{layer.name}/CLAUDE.md", f"the profile {layer.name} {fault}")


def _kernel_texts(doctrine: Doctrine) -> tuple[dict[str, str], list[Finding]]:
    texts, findings = _floors(doctrine)
    invalid = {finding.where for finding in findings}
    keys = [key for key in doctrine.kernel if key not in invalid]
    return dict(zip(keys, texts, strict=True)), findings


def _floors(doctrine: Doctrine) -> tuple[list[str], list[Finding]]:
    texts: list[str] = []
    findings: list[Finding] = []
    for key, entry in doctrine.kernel.items():
        try:
            texts.append(slicer.kernel_text(entry))
        except DoctrineError as exc:
            findings.append(Finding("heading", key, str(exc)))
    return texts, findings


def _compile(doctrine: Doctrine, held: Catalogue, floors: Sequence[str]) -> Compiled:
    """What the sidecars alone put into each output, for layers no home was rendered from."""
    outputs = {"kernel": [*floors]}
    requests: dict[str, str] = {}
    entries = {index.canonical(key) for key in doctrine.kernel}
    for key, section in _entries(doctrine).items():
        told = section.text or section.digest
        if section.level == "request":
            requests[key] = section.text or (held.sources[key].text if key in held.sources else "")
        elif section.level == "role":
            for role in section.roles or ("every",):
                outputs.setdefault(f"role:{role}", []).append(told)
        elif section.level == "trigger":
            outputs.setdefault("trigger", []).append(told)
        elif index.canonical(key) not in entries:
            outputs["kernel"].append(told)
    return Compiled({name: "\n\n".join(texts) for name, texts in outputs.items()}, requests)


def check(doctrine: Doctrine, layers: Sequence[Layer], compiled: Compiled | None = None) -> list[Finding]:
    """Every place where *doctrine* and its *layers* disagree; *compiled* is what a rendered home made of them."""
    held = catalogue(layers)
    sources, findings = _headings(doctrine, held)
    held = replace(held, sources=sources)
    floors, faults = _kernel_texts(doctrine)
    built = _compile(doctrine, held, list(floors.values())) if compiled is None else compiled
    front = _front(doctrine, layers)
    return [
        *findings,
        *faults,
        *_coverage(doctrine, held, layers),
        *_triggers(doctrine, held),
        *_enforcements(doctrine, layers, held),
        *_budgets(doctrine, built, front, held),
        *_duplicates(doctrine, built, floors),
        *_front_door(front, held, built),
        *_templates(doctrine),
        *_citations(layers, held),
    ]
