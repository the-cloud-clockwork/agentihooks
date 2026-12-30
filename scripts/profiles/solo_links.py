from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import shutil
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import tomlkit

from scripts.profiles import solo_documents
from scripts.profiles.solo_documents import Change, Document
from scripts.profiles.solo_types import FOLDER, Profile, SoloError, entries, installer, pages, place, write

RECORD = f"{FOLDER}/solo.json"
BACKUPS = f"{FOLDER}/solo-backup"
IGNORE_OPEN = "# agentihooks solo links, made on each machine by: agentihooks init --here"
IGNORE_CLOSE = "# end of agentihooks solo links"
PAGE_KINDS = ("agents", "commands", "rules")
COPIED = ".claude/rules"
CODEX_AGENTS = ".codex/agents"
WORKERS = 16


@dataclass(frozen=True)
class Link:
    at: str
    to: str
    profile: str
    backup: str = ""
    sha: str = ""


@dataclass(frozen=True)
class Record:
    links: dict[str, Link]
    folders: tuple[str, ...] = ()
    ignore_made: bool = False
    documents: dict[str, Document] = field(default_factory=dict[str, Document])


@dataclass(frozen=True)
class Plan:
    into: Path
    record: Record
    links: dict[str, Link]
    make: tuple[Link, ...]
    drop: tuple[Link, ...]
    clashes: tuple[str, ...]
    documents: dict[str, Change]


@dataclass(frozen=True)
class Report:
    into: Path
    links: tuple[Link, ...]
    made: tuple[Link, ...]
    dropped: tuple[Link, ...]
    left: tuple[Link, ...]
    backups: tuple[str, ...]
    documents: tuple[Change, ...]


def _skills(root: Path) -> list[Path]:
    return [p for p in entries(root) if (p / "SKILL.md").is_file()]


def _claude_offers(profile: Profile) -> dict[tuple[str, str], Path]:
    root = profile.folder / ".claude"
    found = {(".claude/skills", p.name): p for p in _skills(root / "skills")}
    for kind in PAGE_KINDS:
        found.update({(f".claude/{kind}", p.name): p for p in pages(root / kind)})
    text = profile.folder / "CLAUDE.md"
    place = (COPIED, f"{profile.name}.md")
    if text.is_file():
        if place in found:
            raise SoloError(f"profile {profile.name} ships the rule {place[1]}, the name its own CLAUDE.md needs")
        found[place] = text
    return found


def content(at: str, source: Path) -> bytes:
    if not at.endswith(".toml"):
        return source.read_bytes()
    installer()
    from scripts.profiles.render import codex_agent_doc

    doc = codex_agent_doc(source)
    return tomlkit.dumps(doc).encode() if doc else b""


def _codex_offers(profile: Profile) -> dict[tuple[str, str], Path]:
    skills = [*_skills(profile.folder / ".claude" / "skills"), *_skills(profile.folder / ".codex" / "skills")]
    found = {(".agents/skills", p.name): p for p in skills}
    agents = [p for p in pages(profile.folder / ".claude" / "agents") if content(f"{p.stem}.toml", p)]
    return {**found, **{(CODEX_AGENTS, f"{p.stem}.toml"): p for p in agents}}


OFFERS = {"claude": _claude_offers, "codex": _codex_offers}


def sha_of(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def outdated(link: Link) -> bool:
    return bool(link.sha) and sha_of(content(link.at, Path(link.to))) != link.sha


def wanted(into: Path, profiles: Iterable[Profile]) -> dict[str, Link]:
    found: dict[str, Link] = {}
    for profile in profiles:
        offers = [offer for target in profile.targets for offer in OFFERS[target](profile).items()]
        if not offers and not solo_documents.ships(profile):
            raise SoloError(f"profile {profile.name} at {profile.folder} holds nothing to link")
        for (folder, name), item in offers:
            at = place(into, folder, name)
            other = found.get(at)
            if other and other.to != str(item):
                raise SoloError(f"{at} is wanted twice: {other.to} and {item}")
            sha = sha_of(content(name, item)) if folder in (COPIED, CODEX_AGENTS) else ""
            found[at] = Link(at, str(item), profile.name, sha=sha)
    return found


def read_record(into: Path) -> Record:
    path = into / RECORD
    if not path.is_file():
        return Record({})
    try:
        data: dict[str, Any] = json.loads(path.read_text())
        links = [Link(**row) for row in data["links"]]
        documents = {name: Document(**row) for name, row in data.get("documents", {}).items()}
    except (ValueError, KeyError, TypeError) as error:
        raise SoloError(f"{path} is not a readable record of solo links: {error}") from error
    folders = tuple(data.get("folders", ()))
    return Record({link.at: link for link in links}, folders, bool(data.get("ignore_made")), documents)


def holds(into: Path, link: Link) -> bool:
    path = into / link.at
    if link.sha:
        return path.is_file() and not path.is_symlink() and sha_of(path.read_bytes()) == link.sha
    return path.is_symlink() and os.readlink(path) == link.to


def _is_clash(into: Path, link: Link, recorded: Link | None) -> bool:
    path = into / link.at
    if not os.path.lexists(path) or path.is_symlink() and path.resolve() == Path(link.to).resolve():
        return False
    return recorded is None or not holds(into, recorded)


def plan(into: Path, profiles: Iterable[Profile]) -> Plan:
    record = read_record(into)
    listed = list(profiles)
    documents = solo_documents.plan(into, listed, record.documents)
    links = {
        at: replace(link, backup=record.links[at].backup) if at in record.links else link
        for at, link in wanted(into, listed).items()
    }
    make = tuple(link for link in links.values() if not holds(into, link))
    drop = tuple(link for at, link in record.links.items() if at not in links)
    clashes = tuple(link.at for link in make if _is_clash(into, link, record.links.get(link.at)))
    return Plan(into=into, record=record, links=links, make=make, drop=drop, clashes=clashes, documents=documents)


def plan_without(into: Path, name: str) -> Plan:
    record = read_record(into)
    links = {at: link for at, link in record.links.items() if link.profile != name}
    drop = tuple(link for link in record.links.values() if link.profile == name)
    documents = solo_documents.without(into, record.documents, name)
    return Plan(into=into, record=record, links=links, make=(), drop=drop, clashes=(), documents=documents)


def _back_up(into: Path, clashes: Iterable[str]) -> dict[str, str]:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%f")
    moved: dict[str, str] = {}
    for at in clashes:
        backup = f"{BACKUPS}/{stamp}/{at}"
        (into / backup).parent.mkdir(parents=True, exist_ok=True)
        shutil.move(into / at, into / backup)
        moved[at] = backup
    return moved


def _drop(into: Path, link: Link) -> bool:
    path = into / link.at
    if holds(into, link):
        path.unlink()
    if os.path.lexists(path):
        return False
    if link.backup and os.path.lexists(into / link.backup):
        path.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(into / link.backup, path)
        _remove_empty(into, _parents(link.backup))
    return True


def _parents(at: str) -> list[str]:
    return [p.as_posix() for p in Path(at).parents if p.as_posix() != "."]


def _remove_empty(into: Path, folders: Iterable[str]) -> list[str]:
    for folder in sorted(folders, key=len, reverse=True):
        with contextlib.suppress(OSError):
            (into / folder).rmdir()
    return [folder for folder in folders if (into / folder).is_dir()]


def _make(job: tuple[Path, Link]) -> None:
    into, link = job
    path, source = into / link.at, Path(link.to)
    if link.sha:
        write(path, content(link.at, source))
        return
    if path.is_symlink():
        path.unlink()
    path.symlink_to(source, target_is_directory=source.is_dir())


def _ignore_block(links: Iterable[str]) -> list[str]:
    named = sorted([*links, RECORD, BACKUPS])
    return [IGNORE_OPEN, *("/" + re.sub(r"([\\*?\[ ])", r"\\\1", at) for at in named), IGNORE_CLOSE]


def _write_ignore(into: Path, links: Iterable[str], made: bool) -> bool:
    if not any((folder / ".git").exists() for folder in (into, *into.parents)):
        return False
    path = into / ".gitignore"
    existed = path.is_file()
    lines = path.read_text().splitlines() if existed else []
    start = len(lines)
    if IGNORE_OPEN in lines and IGNORE_CLOSE in lines[lines.index(IGNORE_OPEN) :]:
        start = lines.index(IGNORE_OPEN)
        del lines[start : lines.index(IGNORE_CLOSE, start) + 1]
    names = list(links)
    lines[start:start] = _ignore_block(names) if names else []
    if not lines and made:
        path.unlink(missing_ok=True)
        return False
    text = "\n".join(lines) + "\n" if lines else ""
    if (path.read_text() if existed else "") != text:
        write(path, text.encode())
    return made or not existed


def _write_record(into: Path, record: Record) -> None:
    path = into / RECORD
    if not record.links and not record.documents:
        path.unlink(missing_ok=True)
        _remove_empty(into, [BACKUPS, FOLDER])
        return
    rows = [asdict(record.links[at]) for at in sorted(record.links)]
    documents = {name: asdict(document) for name, document in record.documents.items()}
    data = {
        "links": rows,
        "documents": documents,
        "folders": list(record.folders),
        "ignore_made": record.ignore_made,
    }
    write(path, (json.dumps(data, indent=2) + "\n").encode(), 0o600)


def clash_text(plans: Iterable[Plan]) -> str:
    lines = [f"  {found.into / at}" for found in plans for at in found.clashes]
    if not lines:
        return ""
    return "\n".join(
        [
            "nothing was changed: these files belong to the folder and a solo link needs their names",
            *lines,
            "Rename them, or pass --force to move each one into " + BACKUPS + " and link over it.",
        ]
    )


def apply(found: Plan) -> Report:
    into = found.into
    backups = _back_up(into, found.clashes)
    links = {at: replace(link, backup=link.backup or backups.get(at, "")) for at, link in found.links.items()}
    left = tuple(link for link in found.drop if not _drop(into, link))
    written = [change.at for change in found.documents.values() if change.changed and change.text is not None]
    parents = {folder for at in [*(link.at for link in found.make), *written] for folder in _parents(at)}
    fresh = [folder for folder in parents if not (into / folder).is_dir()]
    for folder in sorted(fresh, key=len):
        (into / folder).mkdir(exist_ok=True)
    with ThreadPoolExecutor(WORKERS) as pool:
        list(pool.map(_make, [(into, link) for link in found.make]))
    documents = solo_documents.apply(into, found.documents)
    folders = tuple(_remove_empty(into, sorted({*found.record.folders, *fresh})))
    ignored = [*links, *(change.at for change in found.documents.values() if change.after.made)]
    ignore_made = _write_ignore(into, ignored, found.record.ignore_made)
    _write_record(into, Record(links, folders, ignore_made, documents))
    dropped = tuple(link for link in found.drop if link not in left)
    return Report(
        into, tuple(links.values()), found.make, dropped, left, tuple(backups.values()), tuple(found.documents.values())
    )
