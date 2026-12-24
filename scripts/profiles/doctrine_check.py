"""Checks and search over a rendered profile home: context budgets, references that must resolve, and BM25 lookup."""

from __future__ import annotations

import math
import re
import sys
from collections import Counter
from collections.abc import Collection, Iterator, Mapping, Sequence
from pathlib import Path, PurePosixPath
from typing import Any, cast

from hooks.context import profile_chain
from scripts.profiles import bundle_copy, doctrine, sidecar
from scripts.profiles.sidecar import DoctrineError

BUDGETS = {
    "kernel": 12_000,
    "role": 4_000,
    "trigger": 2_000,
    "digest": 400,
    "instructions": 2_000,
    "opening": 512,
}
PERSONAS = ("CLAUDE.md", "AGENTS.md", "copilot-instructions.md")
CODE = re.compile(r"`([^`\n]*)`")
GUARD = re.compile(r"([a-z][a-z0-9_]*_(?:guard|lockdown|breaker))(?:\.py)?")
LINK = re.compile(r"\]\(<?([^)\s>]+)")
SCHEME = re.compile(r"[a-z][a-z0-9+.-]*:", re.I)
CITED = re.compile(r"((?:[A-Z][\w-]*\s+)*Manifesto)\s+§\s*(\d+(?:\.\d+)*)")
WORD = re.compile(r"[a-z0-9]+")
TITLE_WEIGHT = 3
K1, B = 1.2, 0.75


def _persona(home: Path) -> str:
    path = next((home / name for name in PERSONAS if (home / name).is_file()), None)
    if path is None:
        raise DoctrineError(f"{home} holds no rendered persona")
    return path.read_text()


def _record(home: Path) -> dict[str, Any] | None:
    return doctrine.record(home) if (home / doctrine.DIR / doctrine.INDEX).is_file() else None


def _rows(found: Mapping[str, Any]) -> list[dict[str, str]]:
    return cast(list[dict[str, str]], found["docs"])


def _sections(found: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    return cast(dict[str, dict[str, Any]], (found.get("sidecar") or {}).get("sections") or {})


def measured(home: Path) -> dict[str, int]:
    """Characters per budget: the kernel is everything the persona loads beside its role and its trigger index."""
    persona = _persona(home)
    found = _record(home)
    if found is None:
        return {"kernel": len(persona), **dict.fromkeys([name for name in BUDGETS if name != "kernel"], 0)}
    texts = [(home / row["file"]).read_text() for row in _rows(found) if row["place"] == "role"]
    wide = sum(len(text.encode()) - len(text) for text in texts)
    role = cast(dict[str, list[int]], found["load"])["role"][0] - wide
    sections = _sections(found)
    trigger = len(doctrine.trigger_text((key, row["triggers"], row["digest"]) for key, row in sections.items()))
    instructions = str((found.get("sidecar") or {}).get("instructions", ""))
    return {
        "kernel": len(persona) - role - trigger,
        "role": role,
        "trigger": trigger,
        "digest": max((len(row["digest"]) for row in sections.values()), default=0),
        "instructions": len(instructions),
        "opening": len(instructions.split("\n\n", 1)[0]),
    }


def _layers(home: Path) -> list[Path]:
    state = cast(dict[str, Any], profile_chain.read_state())
    if bundle_copy.is_pinned():
        bundle, shared, user = bundle_copy.current(), bundle_copy.current_shared(), bundle_copy.current_user()
    else:
        bundle = profile_chain.bundle_path(state)
        shared, user = profile_chain.shared_bundle_path(state), profile_chain.user_bundle_path(state)
    chain = ",".join(profile_chain.rendered_chain(home))
    dirs = profile_chain.profile_dirs(bundle, chain, profile_chain.linked_profiles(state), user, shared)
    roots = [root for root in (bundle, shared, user) if root is not None]
    layers = [profile_chain.layer_root(root) for root in roots]
    return layers + [path for _, path in profile_chain.unlayered(dirs, roots)]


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


def _citation_faults(name: str, text: str, ids: Collection[str], aliases: Mapping[str, Sequence[str]]) -> Iterator[str]:
    for title, number in dict.fromkeys(CITED.findall(text)):
        words = title.split()
        for start in range(len(words)):
            try:
                doctrine.resolve(f"{' '.join(words[start:])} §{number}", ids, aliases)
            except doctrine.AmbiguousCitation as exc:
                yield f"{name}: {exc}"
            except DoctrineError:
                continue
            break


def _sidecar_faults(home: Path, found: Mapping[str, Any], registry: Collection[str]) -> Iterator[str]:
    for key, row in _sections(found).items():
        for enforcement in cast(list[str], row["enforcements"]):
            if enforcement not in registry:
                yield f"{key} names the enforcement {enforcement}, which no layer has"
        for asset, file in cast(dict[str, str], row["assets"]).items():
            if not (home / file).is_file():
                yield f"{key} names the missing asset {asset}"


def _skill_folder(home: Path, name: str) -> Path:
    kept = home / doctrine.DIR / "skills" / name
    return kept if kept.is_dir() else home / "skills" / name


def _documents(home: Path, found: Mapping[str, Any] | None) -> dict[str, str]:
    if found is not None:
        return {row["id"]: (home / row["file"]).read_text() for row in _rows(found)}
    skills = sorted((home / "skills").glob("*/SKILL.md"))
    return {"persona": _persona(home), **{f"skill/{path.parent.name}": path.read_text() for path in skills}}


def faults(home: Path) -> list[str]:
    """Every reference in the home's documents that names something missing, unsafe or ambiguous."""
    _persona(home)
    found = _record(home)
    registry = sidecar.registered(_layers(home))
    ids = {item for row in _rows(found) for item in (row["id"], row["group"])} if found else set[str]()
    aliases = doctrine.aliases_of(found) if found else {}
    problems: list[str] = []
    for name, text in _documents(home, found).items():
        prose = _prose(text)
        problems += _guard_faults(name, prose, registry)
        problems += _citation_faults(name, prose, ids, aliases)
        if name.startswith("skill/"):
            problems += _link_faults(name, prose, _skill_folder(home, name.removeprefix("skill/")))
    return problems + list(_sidecar_faults(home, found, registry) if found else ())


def check(home: Path) -> int:
    for name, size in measured(home).items():
        over = "  over budget" if size > BUDGETS[name] else ""
        print(f"{name:<13}{size:>7} of {BUDGETS[name]:>6} characters{over}")
    found = faults(home)
    for fault in found:
        print(f"FAULT: {fault}")
    print(f"{len(found)} faults")
    return 1 if found else 0


def rank(texts: Mapping[str, str], query: str) -> list[tuple[str, float]]:
    """The documents that hold a query word, best BM25 score first and equal scores by id."""
    counts = {key: Counter(WORD.findall(text.casefold())) for key, text in texts.items()}
    sizes = {key: count.total() for key, count in counts.items()}
    average = sum(sizes.values()) / len(sizes) if sizes else 0.0
    scores: dict[str, float] = {}
    for word in dict.fromkeys(WORD.findall(query.casefold())):
        holding = [key for key, count in counts.items() if word in count]
        weight = math.log(1 + (len(counts) - len(holding) + 0.5) / (len(holding) + 0.5))
        for key in holding:
            times = counts[key][word]
            length = K1 * (1 - B + B * sizes[key] / average)
            scores[key] = scores.get(key, 0.0) + weight * times * (K1 + 1) / (times + length)
    return sorted(scores.items(), key=lambda item: (-item[1], item[0]))


def lookup(home: Path, query: str, limit: int) -> int:
    rows = {row["id"]: row for row in _rows(doctrine.record(home))}
    texts = {
        key: f"{key} {row['description']} " * TITLE_WEIGHT + (home / row["file"]).read_text()
        for key, row in rows.items()
    }
    found = rank(texts, query)[: max(limit, 1)]
    if not found:
        print(f"no document matches {query}", file=sys.stderr)
        return 1
    for key, _ in found:
        print(f"{key} — {rows[key]['description'] or key}")
    return 0
