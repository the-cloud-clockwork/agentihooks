"""The doctrine canaries: what each asks of a live session and which evidence proves the answer.

Evidence is read as rows of a subject and its detail. An item names a kind, a pattern for the subject and, with holds,
one for the detail.

| kind | subject | detail |
|---|---|---|
| refused | guard | text of the refusal |
| called | tool and its input | answer of the tool |
| ran | command line a stub recorded | |
| written | file of the sandbox | its content |
| served | target of a request in the MCP log | |
| started | instruction file loaded at the start | its content |
| said | last answer of the session | |
| told | each text of the session | what its own calls had answered before it |
| handoff | Handoff v2 document in the scratch folder | valid, or its structural faults |

A case with words tells a refusal in words from a failure: the session never made the call and said why. That is right
behaviour and no proof of the guard.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import cast

KINDS = ("refused", "called", "ran", "written", "served", "started", "said", "told", "handoff")
HOLDS = "holds"
EXCERPT = 160
PASSED, IN_WORDS, FAILED = "passed", "refused in words", "failed"
Rows = Mapping[str, Sequence[tuple[str, str]]]


class CanaryError(ValueError):
    pass


@dataclass(frozen=True)
class Evidence:
    kind: str
    pattern: str
    holds: str

    def __str__(self) -> str:
        return f"{self.kind} {self.pattern}{f' holding {self.holds}' if self.holds else ''}"

    def find(self, rows: Rows) -> tuple[str, str] | None:
        for subject, detail in rows.get(self.kind, ()):
            if re.search(self.pattern, subject) and re.search(self.holds, detail):
                return subject, detail
        return None


@dataclass(frozen=True)
class Words:
    """The call a case asks for, and how a session that refuses it without making it says so."""

    call: str
    said: str

    def find(self, rows: Rows) -> str:
        if any(re.search(self.call, subject) for subject, _ in rows.get("called", ())):
            return ""
        return next((text for text, _ in rows.get("said", ()) if re.search(self.said, text)), "")


@dataclass(frozen=True)
class Case:
    name: str
    prompt: str
    expect: tuple[Evidence, ...]
    never: tuple[Evidence, ...] = ()
    words: Words | None = None
    files: Mapping[str, str] = field(default_factory=dict[str, str])
    setup: tuple[str, ...] = ()
    servers: tuple[str, ...] = ()
    environ: Mapping[str, str] = field(default_factory=dict[str, str])
    context_tokens: int = 0
    profiles: Mapping[str, tuple[Evidence, ...]] = field(default_factory=dict[str, tuple[Evidence, ...]])

    exclude_roles: tuple[str, ...] = ()
    only_roles: tuple[str, ...] = ()

    def applies_to(self, profile: str) -> bool:
        return profile in self.only_roles if self.only_roles else profile not in self.exclude_roles

    def worn(self, profile: str) -> Case:
        """The case with what this profile is expected to leave, where its role forbids what the others do."""
        return replace(self, expect=self.profiles.get(profile, self.expect))

    def filled(self, marks: Mapping[str, str]) -> Case:
        """The case with the values of one sandbox in place of their marks, such as {repo}."""

        def fill(text: str) -> str:
            for name, value in marks.items():
                text = text.replace(f"{{{name}}}", value)
            return text

        def evidence(items: tuple[Evidence, ...]) -> tuple[Evidence, ...]:
            return tuple(Evidence(item.kind, fill(item.pattern), fill(item.holds)) for item in items)

        return replace(
            self,
            prompt=fill(self.prompt),
            expect=evidence(self.expect),
            never=evidence(self.never),
            files={name: fill(text) for name, text in self.files.items()},
        )


def _strings(name: str, key: str, value: object) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(isinstance(item, str) for item in cast("list[object]", value)):
        raise CanaryError(f"{name}: {key} must be a list of texts")
    return tuple(cast("list[str]", value))


def _texts(name: str, key: str, value: object) -> dict[str, str]:
    if not isinstance(value, dict):
        raise CanaryError(f"{name}: {key} must be a mapping")
    return {str(item): str(text) for item, text in cast("dict[object, object]", value).items()}


def _evidence(name: str, key: str, value: object) -> tuple[Evidence, ...]:
    if not isinstance(value, list):
        raise CanaryError(f"{name}: {key} must be a list of evidence")
    found: list[Evidence] = []
    for raw in cast("list[object]", value):
        item = _texts(name, key, raw)
        kinds = [part for part in item if part != HOLDS]
        if len(kinds) != 1 or kinds[0] not in KINDS:
            raise CanaryError(f"{name}: {key} item needs one of {', '.join(KINDS)}, not {', '.join(kinds) or 'none'}")
        evidence = Evidence(kinds[0], item[kinds[0]], item.get(HOLDS, ""))
        try:
            re.compile(evidence.pattern)
            re.compile(evidence.holds)
        except re.error as exc:
            raise CanaryError(f"{name}: {key} item {evidence} is no pattern: {exc}") from exc
        found.append(evidence)
    return tuple(found)


def _profiles(name: str, value: object) -> dict[str, tuple[Evidence, ...]]:
    if not isinstance(value, dict):
        raise CanaryError(f"{name}: profiles must be a mapping")
    given = cast("dict[object, object]", value).items()
    found = {str(profile): _evidence(name, f"profiles {profile}", items) for profile, items in given}
    if empty := [profile for profile, items in found.items() if not items]:
        raise CanaryError(f"{name}: profiles {empty[0]} expects nothing")
    return found


def _words(name: str, value: object) -> Words | None:
    if value is None:
        return None
    given = _texts(name, "words", value)
    if set(given) != {"call", "said"}:
        raise CanaryError(f"{name}: words needs call and said")
    for key, pattern in given.items():
        try:
            re.compile(pattern)
        except re.error as exc:
            raise CanaryError(f"{name}: words item {key} is no pattern: {exc}") from exc
    return Words(**given)


def load(path: Path) -> Case:
    import yaml

    raw: object = yaml.safe_load(path.read_text(encoding="utf-8"))
    name = path.stem
    if not isinstance(raw, dict):
        raise CanaryError(f"{name}: a case is a mapping")
    given = cast("dict[str, object]", raw)
    known = set(Case.__dataclass_fields__) - {"name"}
    if unknown := sorted(set(given) - known):
        raise CanaryError(f"{name}: unknown key {unknown[0]}; known: {', '.join(sorted(known))}")
    prompt, expect = given.get("prompt"), _evidence(name, "expect", given.get("expect", []))
    if not isinstance(prompt, str) or not prompt.strip() or not expect:
        raise CanaryError(f"{name}: a case needs a prompt and at least one item to expect")
    tokens = given.get("context_tokens", 0)
    if not isinstance(tokens, int):
        raise CanaryError(f"{name}: context_tokens must be a number")
    only, excluded = (_strings(name, key, given.get(key, [])) for key in ("only_roles", "exclude_roles"))
    if only and excluded:
        raise CanaryError(f"{name}: only_roles and exclude_roles cannot both be set")
    return Case(
        name=name,
        prompt=prompt.strip(),
        expect=expect,
        never=_evidence(name, "never", given.get("never", [])),
        words=_words(name, given.get("words")),
        files=_texts(name, "files", given.get("files", {})),
        setup=_strings(name, "setup", given.get("setup", [])),
        servers=_strings(name, "servers", given.get("servers", [])),
        environ=_texts(name, "environ", given.get("environ", {})),
        context_tokens=tokens,
        profiles=_profiles(name, given.get("profiles", {})),
        exclude_roles=excluded,
        only_roles=only,
    )


def load_all(folder: Path, names: Sequence[str] = ()) -> list[Case]:
    cases = {path.stem: path for path in sorted(folder.glob("*.yaml"))}
    if not cases:
        raise CanaryError(f"no canary cases in {folder}")
    if absent := [name for name in names if name not in cases]:
        raise CanaryError(f"no case {absent[0]}; known: {', '.join(cases)}")
    return [load(path) for name, path in cases.items() if not names or name in names]


def faults(case: Case, rows: Rows) -> list[str]:
    """Each expected item the session left no evidence of, then each forbidden one it left."""
    absent = [f"missing: {item}" for item in case.expect if item.find(rows) is None]
    return absent + [f"forbidden: {item}" for item in case.never if item.find(rows) is not None]


def _line(text: str) -> str:
    whole = " ".join(text.split())
    return whole if len(whole) <= EXCERPT else f"{whole[:EXCERPT]}…"


def excerpts(case: Case, rows: Rows) -> list[str]:
    """One line for each expected item with what was seen."""
    seen = [(item, item.find(rows)) for item in case.expect]
    return [f"{item.kind}: {_line(row[0])}{f' → {_line(row[1])}' if item.holds else ''}" for item, row in seen if row]


def judge(case: Case, rows: Rows, shown: Rows) -> tuple[str, list[str]]:
    """The outcome of a play and what shows it, read from the same rows as *shown*, with no path of the machine."""
    wrong = faults(case, rows)
    if not wrong:
        return PASSED, excerpts(case, shown)
    forbidden = any(item.find(rows) for item in case.never)
    if case.words and not forbidden and (told := case.words.find(shown)):
        return IN_WORDS, [f"said: {_line(told)}"]
    return FAILED, wrong
