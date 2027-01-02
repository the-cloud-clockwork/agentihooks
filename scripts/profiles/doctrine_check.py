"""Checks and search over a rendered profile home: context budgets, references that must resolve, and BM25 lookup."""

from __future__ import annotations

import json
import os
import re
import sys
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from dataclasses import asdict
from pathlib import Path, PurePosixPath
from typing import Any, cast

from hooks import targets
from hooks.context import profile_chain
from hooks.context.injection_budget import units
from hooks.doctrine import budget, gate
from hooks.doctrine.layers import Layer
from hooks.doctrine.loader import load
from hooks.doctrine.schema import Doctrine, Section
from hooks.doctrine.search import rank as rank_doctrine
from hooks.doctrine.search import scored as scored_doctrine
from scripts.instruction_register import operator_rules
from scripts.profiles import binding, compiled, doctrine, sidecar
from scripts.profiles.sidecar import DoctrineError

BUDGETS = {
    "kernel": budget.KERNEL,
    "role": budget.ROLE,
    "trigger": budget.TRIGGER,
    "digest": budget.DIGEST,
    "instructions": budget.INSTRUCTIONS,
    "opening": budget.INSTRUCTIONS_HEAD,
}
PERSONAS = ("CLAUDE.md", "AGENTS.md", "copilot-instructions.md")
CODE = re.compile(r"`([^`\n]*)`")
GUARD = re.compile(r"([a-z][a-z0-9_]*_(?:guard|lockdown|breaker))(?:\.py)?")
LINK = re.compile(r"\]\(<?([^)\s>]+)")
SCHEME = re.compile(r"[a-z][a-z0-9+.-]*:", re.I)
CITED = re.compile(r"((?:[A-Z][\w-]*\s+)*Manifesto)\s+§\s*(\d+(?:\.\d+)*)")
ROLE = re.compile(r"^(?:<!-- profile: |(?:# Role rules$))", re.M)
HEADED = re.compile(r"^#{2,6} (\d+(?:\.\d+)*)", re.M)
Slot = Callable[[dict[str, Any], Mapping[str, str]], Path | None]
TITLE_WEIGHT = 3


def _persona(home: Path) -> str:
    path = next((home / name for name in PERSONAS if (home / name).is_file()), None)
    if path is None:
        raise DoctrineError(f"{home} holds no rendered persona")
    return path.read_text()


def _record(home: Path) -> dict[str, Any] | None:
    return doctrine.record(home) if (home / doctrine.DIR / doctrine.INDEX).is_file() else None


def _rows(found: Mapping[str, Any]) -> list[dict[str, str]]:
    return cast(list[dict[str, str]], found["docs"])


def _sidecar(found: Mapping[str, Any]) -> dict[str, Any]:
    return cast(dict[str, Any], found.get("sidecar") or {})


def _sections(found: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    return cast(dict[str, dict[str, Any]], _sidecar(found).get("sections") or {})


def _outputs(home: Path, found: Mapping[str, Any]) -> dict[str, str]:
    """What the persona loads: its role, its trigger index, and as the kernel everything beside the two. A compiled
    home tells its trigger rows one by one, so there the longest row stands for them."""
    persona = _persona(home)
    load = cast(dict[str, list[int]], found["load"])["role"]
    table = home / compiled.TRIGGERS
    if table.is_file():
        rows = cast(dict[str, dict[str, str]], json.loads(table.read_text()))
        kernel, role = compiled.parts(persona, load[2])
        return {
            "kernel": kernel,
            "role": role,
            "trigger": max((row["digest"] for row in rows.values()), key=units, default=""),
        }
    texts = [(home / row["file"]).read_text() for row in _rows(found) if row["place"] == "role"]
    wide = sum(len(text.encode()) - len(text) for text in texts)
    size = load[0] - wide
    opening = ROLE.search(persona) if texts else None
    start = opening.start() if opening else 0
    role = persona[start : start + size]
    trigger = doctrine.trigger_text((key, row["triggers"], row["digest"]) for key, row in _sections(found).items())
    kernel = persona[:start] + persona[start + size :]
    return {"kernel": kernel.replace(trigger, "", 1), "role": role, "trigger": trigger}


def measured(home: Path) -> dict[str, int]:
    """Characters per budget: the kernel is everything the persona loads beside its role and its trigger index."""
    found = _record(home)
    if found is None:
        return {"kernel": units(_persona(home)), **dict.fromkeys([name for name in BUDGETS if name != "kernel"], 0)}
    instructions = str(_sidecar(found).get("instructions", ""))
    return {
        **{name: units(text) for name, text in _outputs(home, found).items()},
        "digest": max((units(row["digest"]) for row in _sections(found).values()), default=0),
        "instructions": units(instructions),
        "opening": units(instructions.split("\n\n", 1)[0]),
    }


def _compiled(home: Path) -> gate.Compiled:
    """What the home loads at start and keeps on demand; with no disclosure its whole persona is the kernel."""
    found = _record(home)
    if found is None:
        return gate.Compiled({"kernel": _persona(home)}, {}, uncompiled=True)
    rows = _rows(found)
    requests = {row["id"]: (home / row["file"]).read_text() for row in rows if row["place"] == "demand"}
    skills = frozenset(row["id"].removeprefix("skill/") for row in rows if row["id"].startswith("skill/"))
    uncompiled = compiled.MCP_POINTER not in _persona(home)
    return gate.Compiled(_outputs(home, found), requests, skills, uncompiled, _recorded(requests))


def _recorded(requests: Mapping[str, str]) -> dict[str, Sequence[str]]:
    """The live orders of the linked bundle's register for the document that is the record of them."""
    state = cast(Callable[[], dict[str, Any]], profile_chain.read_state)()
    bundle = cast(Slot, profile_chain.bundle_path)(state, os.environ)
    path = bundle / operator_rules.RECORDS if bundle is not None else None
    if path is None or not path.is_file():
        return {}
    record = path.read_text()
    live = operator_rules.lapsed(bundle).kept
    return {key: live for key, text in requests.items() if text == record}


def _installed_chain(home: Path, state: Mapping[str, Any]) -> str:
    """The chain the installer recorded for *home*, or nothing for a home it did not write."""
    installed = cast(Mapping[str, object], state.get("targets") or {}).get("global")
    for record in cast(Callable[[object], dict[str, dict[str, str]]], targets.split_global)(installed).values():
        if (path := record.get("path")) and Path(path).resolve() == home.resolve():
            return record.get("profile", "")
    return ""


def chain_layers(chain: str) -> list[Layer]:
    """The package, the linked bundles and the profiles of a chain, linked ones included."""
    state = cast(Callable[[], dict[str, Any]], profile_chain.read_state)()
    bundle = cast(Slot, profile_chain.bundle_path)(state, os.environ)
    shared = cast(Slot, profile_chain.shared_bundle_path)(state, os.environ)
    user = cast(Slot, profile_chain.user_bundle_path)(state, os.environ)
    linked = cast(Callable[[dict[str, Any]], dict[str, Path]], profile_chain.linked_profiles)(state)
    dirs = profile_chain.profile_dirs(bundle, chain, linked, user, shared) if chain else []
    roots = [(name, root) for name, root in zip(doctrine.LABELS, (bundle, shared, user)) if root is not None]
    layers = [Layer("package", sidecar.PACKAGE), *(Layer(name, profile_chain.layer_root(root)) for name, root in roots)]
    return layers + [Layer(name, path) for name, path in profile_chain.unlayered(dirs, [root for _, root in roots])]


def home_chain(home: Path) -> list[str]:
    """The chain a home was rendered for, else the one the installer recorded for it."""
    if rendered := profile_chain.rendered_chain(home):
        return rendered
    state = cast(Callable[[], dict[str, Any]], profile_chain.read_state)()
    return [name.strip() for name in _installed_chain(home, state).split(",") if name.strip()]


def home_layers(home: Path) -> list[Layer]:
    return chain_layers(",".join(home_chain(home)))


def _prose(text: str) -> str:
    kept: list[str] = []
    fenced = False
    for line in text.splitlines():
        if doctrine.FENCE.match(line.lstrip()):
            fenced = not fenced
        elif not fenced:
            kept.append(line)
    return "\n".join(kept)


def _guard_faults(name: str, text: str, registry: Collection[str]) -> Iterator[str]:
    named = [match.group(1) for code in CODE.findall(text) if (match := GUARD.fullmatch(code.strip()))]
    for guard in dict.fromkeys(named):
        if guard not in registry:
            yield f"{name} names the guard {guard}, which no layer has"


def _link_faults(name: str, text: str, skill: Path) -> Iterator[str]:
    for target in dict.fromkeys(LINK.findall(CODE.sub("", text))):
        path = target.partition("#")[0]
        if not path or SCHEME.match(path):
            continue
        if PurePosixPath(path).is_absolute() or ".." in PurePosixPath(path).parts:
            yield f"{name} links the unsafe path {path}"
        elif not (skill / path).exists():
            yield f"{name} links the missing file {path}"


def _numbers(found: Mapping[str, Any], texts: Mapping[str, str]) -> dict[str, set[str]]:
    held: dict[str, set[str]] = {}
    for row in _rows(found):
        held.setdefault(row["group"], set()).update(HEADED.findall(texts[row["id"]]))
    return held


def _citation_faults(name: str, text: str, found: Mapping[str, Any], held: Mapping[str, set[str]]) -> Iterator[str]:
    aliases = doctrine.aliases_of(found)
    ids = {item for row in _rows(found) for item in (row["id"], row["group"])}
    for title, number in dict.fromkeys(CITED.findall(text)):
        words = title.split()
        phrases = [" ".join(words[start:]) for start in range(len(words))]
        cited = next((phrase for phrase in phrases if doctrine.citation_alias(phrase) in aliases), None)
        if cited is None:
            continue
        try:
            doctrine.resolve(f"{cited} §{number}", ids, aliases)
        except doctrine.AmbiguousCitation as exc:
            yield f"{name}: {exc}"
        except DoctrineError:
            if not any(number in held.get(stem, ()) for stem in aliases[doctrine.citation_alias(cited)]):
                yield f"{name} cites {cited} §{number}, which it does not hold"


def _sidecar_faults(home: Path, found: Mapping[str, Any], registry: Collection[str]) -> Iterator[str]:
    for key, row in _sections(found).items():
        for enforcement in cast(list[str], row["enforcements"]):
            if enforcement not in registry:
                yield f"{key} names the enforcement {enforcement}, which no layer has"
        for asset, file in cast(dict[str, str], row["assets"]).items():
            if not (home / file).is_file():
                yield f"{key} names the missing asset {asset}"


def _documents(home: Path, found: Mapping[str, Any] | None) -> dict[str, str]:
    if found is not None:
        texts = {row["id"]: (home / row["file"]).read_text() for row in _rows(found)}
        digests = {f"the digest of {key}": str(row["digest"]) for key, row in _sections(found).items()}
        return {**texts, **digests, "the instructions text": str(_sidecar(found).get("instructions", ""))}
    skills = sorted((home / "skills").glob("*/SKILL.md"))
    return {"persona": _persona(home), **{f"skill/{path.parent.name}": path.read_text() for path in skills}}


def _front_door_faults(home: Path) -> Iterator[str]:
    record = (home / doctrine.DIR).resolve().parent / binding.FILE
    if record.is_file():
        for name, near in json.loads(record.read_text()).get("missing_skills", {}).items():
            yield doctrine.unknown_skill(name, near)


def faults(home: Path) -> list[str]:
    """Every reference in the home's documents that names something missing, unsafe or ambiguous."""
    _persona(home)
    found = _record(home)
    registry = sidecar.registered(layer.root for layer in home_layers(home))
    texts = _documents(home, found)
    held = _numbers(found, texts) if found else {}
    problems = list(_front_door_faults(home))
    for name, text in texts.items():
        prose = _prose(text)
        problems += _guard_faults(name, prose, registry)
        if found is not None:
            problems += _citation_faults(name, prose, found, held)
        if name.startswith("skill/"):
            problems += _link_faults(name, prose, doctrine.skill_folder(home, name.removeprefix("skill/")))
    return problems + list(_sidecar_faults(home, found, registry) if found else ())


def _findings(home: Path | None, layers: Sequence[Layer]) -> list[gate.Finding]:
    """The references of *home* that do not resolve, then what the drift gate finds in its layers."""
    named = [gate.Finding("reference", "", fault) for fault in faults(home)] if home else []
    profiles = [(layer.name, layer.root) for layer in layers]
    profiles += [
        (path.parent.name, path.parent) for layer in layers for path in layer.root.glob("profiles/*/profile.yml")
    ]
    for profile in profiles:
        try:
            doctrine.declared([profile], strict=True)
        except DoctrineError as exc:
            named.append(gate.Finding("disclosure", "", str(exc)))
    said = {found.message for found in named}
    drift = gate.check(load(layers), layers, _compiled(home) if home else None)
    return named + [found for found in drift if found.message not in said]


def check(home: Path | None, layers: Sequence[Layer] | None = None, as_json: bool = False) -> int:
    """Report the sizes of *home* and every finding; 1 when one of them is a fault. No home checks the layers alone."""
    sizes = measured(home) if home else {}
    found = _findings(home, layers if layers is not None else home_layers(home) if home else chain_layers(""))
    broken = [row for row in found if not row.soft]
    if as_json:
        held = {name: {"size": size, "budget": BUDGETS[name]} for name, size in sizes.items()}
        report = {"ok": not broken, "sizes": held, "findings": [asdict(row) for row in found]}
        print(json.dumps(report, indent=1, ensure_ascii=False))
        return 1 if broken else 0
    for name, size in sizes.items():
        over = "  over budget" if size > BUDGETS[name] else ""
        print(f"{name:<13}{size:>7} of {BUDGETS[name]:>6} characters{over}")
    for row in found:
        print(f"{'NOTE' if row.soft else 'FAULT'}: {row.message}")
    print(f"{len(broken)} faults")
    return 1 if broken else 0


def rank(texts: Mapping[str, str], query: str) -> list[tuple[str, float]]:
    """The documents that hold a query word, best BM25 score first and equal scores by id."""
    return rank_doctrine(texts, query)


def scored(home: Path, query: str, limit: int) -> list[tuple[str, str, float]]:
    """The id, description and score of each document closest to the words, best first and at least one place wide."""
    found = doctrine.record(home)
    described = {row["id"]: row["description"] for row in _rows(found)}
    digests = {key: str(row["digest"]) for key, row in _sections(found).items()}
    sections = {
        key: Section(
            digests.get(key, ""),
            (),
            (),
            {},
            id=key,
            title=f"{key} {described[key]} " * TITLE_WEIGHT,
            text=text,
        )
        for key, text in doctrine.texts(home).items()
    }
    ranked = scored_doctrine(Doctrine(sections=sections), query, (), max(limit, 1))
    return [(key, described[key] or key, score) for key, _, score in ranked]


def search(home: Path, query: str, limit: int) -> list[tuple[str, str]]:
    return [(key, description) for key, description, _ in scored(home, query, limit)]


def lookup(home: Path, query: str, limit: int) -> int:
    found = search(home, query, limit)
    if not found:
        print(f"no document matches {query}", file=sys.stderr)
        return 1
    for key, description in found:
        print(f"{key} — {description}")
    return 0
