"""Skills kept as real folders: copied whole, known by the hashes of their files and recorded in the install state.

Only a folder with a row under ``managed_skills`` in state.json, or a link the installer recorded, is ever replaced or
removed; a folder someone changed since is set aside, not deleted.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import tempfile
import uuid
from collections.abc import Callable, Collection, Generator, Iterable, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any, cast

Row = dict[str, Any]
KEY = "managed_skills"
LINKS = "managed_links"
NAMED = "named_skills"
RECORDS = (KEY, LINKS, NAMED)
KIND = "skills"
CACHE = "__pycache__"
SKILL_FILE = "SKILL.md"
STAGE = ".agentihooks-stage-"
SET_ASIDE = "set-aside"


def _installer() -> Any:
    from scripts.targets._common import install_module

    return install_module()


def _say(line: str) -> None:
    _installer()._cprint(line)


def manifest(skill_dir: Path) -> dict[str, Any]:
    """The skill in the shape of FastMCP's ``_manifest``, with the execute bits and the inner links beside its files."""
    files: list[dict[str, Any]] = []
    modes: dict[str, int] = {}
    links: dict[str, str] = {}
    for path in sorted(skill_dir.rglob("*")):
        name = path.relative_to(skill_dir)
        if CACHE in name.parts:
            continue
        if path.is_symlink():
            links[name.as_posix()] = str(path.readlink())
        elif path.is_file():
            data = path.read_bytes()
            files.append(
                {"path": name.as_posix(), "size": len(data), "hash": f"sha256:{hashlib.sha256(data).hexdigest()}"}
            )
            if bits := path.stat().st_mode & 0o111:
                modes[name.as_posix()] = bits
    return {"skill": skill_dir.name, "files": files, "modes": modes, "links": links}


def digest(folder: Path) -> str:
    """One digest of all the folder holds but Python's cache, or "" when no real folder is there."""
    if folder.is_symlink() or not folder.is_dir():
        return ""
    held = manifest(folder)
    entries = {name: f"link:{target}" for name, target in held["links"].items()}
    for file in held["files"]:
        entries[file["path"]] = f"{held['modes'].get(file['path'], 0)}:{file['hash'].removeprefix('sha256:')}"
    found = hashlib.sha256()
    for name in sorted(entries, key=PurePosixPath):
        found.update(f"{name}\0{entries[name]}\0".encode())
    return found.hexdigest()


def copy(source: Path, folder: Path, listed: bool = True) -> None:
    """Copy a skill whole, its inner links kept; one that is not listed goes without the file harnesses list it by. The
    folders of a read only source become writable: one that is not can neither be moved into place nor replaced."""

    def skipped(directory: str, names: list[str]) -> set[str]:
        hidden = {CACHE} if listed or Path(directory) != source else {CACHE, SKILL_FILE}
        return hidden.intersection(names)

    shutil.copytree(source, folder, symlinks=True, ignore=skipped)
    for place, _, _ in folder.walk():
        place.chmod(place.stat().st_mode | 0o700)


def resolve(names: Iterable[str], layer_roots: Sequence[Path]) -> dict[str, Path]:
    """The folder of each name in the highest layer that ships it; a name no layer ships is left out."""
    found: dict[str, Path] = {}
    for name in names:
        for root in layer_roots:
            if (root / name / SKILL_FILE).is_file():
                found[name] = root / name
    return found


def recorded(state: Mapping[str, Any]) -> dict[Path, Row]:
    """The row of every copied skill in an install state, those an earlier version kept among the links included."""
    links = cast(list[Row], state.get(LINKS) or [])
    earlier = {Path(row["link"]): row for row in links if row.get("kind") == KIND and "digest" in row}
    return {**earlier, **{Path(path): row for path, row in cast(dict[str, Row], state.get(KEY) or {}).items()}}


def rows() -> dict[Path, Row]:
    return recorded(_installer()._load_state())


def carried(home: Path) -> dict[str, Any]:
    """The record of the copies and links that stay when one home is cleaned: without it they would count as the
    operator's."""
    links: dict[str, Row] = _installer()._state_links()
    stays = [row for path, row in links.items() if row.get("kind") == KIND and Path(path).parent != home / KIND]
    return {KEY: {str(path): row for path, row in rows().items() if path.parent != home / KIND}, LINKS: stays}


def _record(written: Mapping[Path, Row], gone: Collection[Path] = ()) -> None:
    if not written and not gone:
        return
    _i = _installer()
    state = _i._load_state()
    kept = {**recorded(state), **written}
    state[KEY] = {str(path): kept[path] for path in sorted(kept) if path not in gone}
    replaced = {str(path) for path in (*kept, *gone)}
    state[LINKS] = [row for row in cast(list[Row], state.get(LINKS) or []) if row["link"] not in replaced]
    _i._save_state(state)


def ours(path: Path, row: Row | None, link: Row | None = None) -> bool:
    """Whether the path is free, the link the installer recorded, or a folder it wrote."""
    if path.is_symlink():
        return link is not None and os.readlink(path).rstrip("/") == str(link.get("target", "")).rstrip("/")
    return not path.exists() or row is not None


def _installed_link(path: Path, links: dict[str, Row]) -> bool:
    """Whether the installer made this link. A link older than the record counts by where it points, in a Claude home
    alone: the folder other tools share holds the operator's own links into the same sources."""
    _i = _installer()
    if not path.is_symlink():
        return False
    if path.parent in (_i.CLAUDE_HOME / KIND, Path.home() / ".claude" / KIND):
        return bool(_i._link_is_managed(path, links))
    return ours(path, None, links.get(str(path)))


def set_aside(path: Path, name: str) -> None:
    kept = (
        _installer().AGENTIHOOKS_STATE_DIR / SET_ASIDE / f"{datetime.now():%Y%m%d%H%M%S}-{uuid.uuid4().hex[:6]}-{name}"
    )
    kept.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(path, kept)
    _say(f"  [!!] {name} was changed after it was installed: the changed copy is kept at {kept}")


def clear(path: Path, row: Row | None) -> None:
    """Empty a path that is ours, keeping a copy that no longer matches its row."""
    if path.is_symlink():
        path.unlink()
    elif path.exists():
        if row is not None and digest(path) == row["digest"]:
            shutil.rmtree(path)
        else:
            set_aside(path, path.name)


@contextmanager
def stage(folder: Path) -> Generator[Path]:
    """A place beside the folder's own entries, on its file system, emptied of what a killed run left."""
    folder.mkdir(parents=True, exist_ok=True)
    for left in folder.glob(f"{STAGE}*"):
        shutil.rmtree(left)
    with tempfile.TemporaryDirectory(prefix=STAGE, dir=folder) as place:
        yield Path(place)


@dataclass(frozen=True)
class Wanted:
    source: Path
    listed: bool = True


@dataclass(frozen=True)
class SyncReport:
    written: tuple[str, ...] = ()
    kept: tuple[str, ...] = ()
    skipped: tuple[str, ...] = ()
    removed: tuple[str, ...] = ()


def _listing(row: Row | None) -> set[str]:
    """The owners whose harness lists the skill; an earlier version kept one answer for all of them."""
    if row is None:
        return set()
    held = row.get("listed", True)
    if isinstance(held, list):
        return set(cast(list[str], held))
    return set(cast(list[str], row["owners"])) if held else set()


def _row(owner: str, skill: Wanted, row: Row | None) -> Row:
    owners = {owner, *(cast(list[str], row["owners"]) if row else ())}
    listing = _listing(row) - {owner} | ({owner} if skill.listed else set[str]())
    now = datetime.now(timezone.utc).isoformat()
    return {"target": str(skill.source), "owners": sorted(owners), "listed": sorted(listing), "recorded_at": now}


@contextmanager
def published(owner: str, folder: Path, wanted: Mapping[str, Wanted]) -> Generator[SyncReport]:
    """Copy each wanted skill beside its place, and move the changed ones in once the block ends well. A skill another
    owner of the folder has listed stays listed."""
    before, links = rows(), _installer()._state_links()
    new: dict[Path, Row] = {}
    changed: list[Path] = []
    skipped: list[str] = []
    with stage(folder) as place:
        for name, skill in sorted(wanted.items()):
            path = folder / name
            row = before.get(path)
            if not ours(path, row) and not _installed_link(path, links):
                _say(f"  [!!] skill '{name}' exists at {path} and agentihooks did not write it; skipping")
                skipped.append(name)
                continue
            fresh = _row(owner, skill, row)
            copy(skill.source, place / name, bool(fresh["listed"]))
            held = digest(place / name)
            new[path] = {**fresh, "digest": held}
            if digest(path) != held:
                changed.append(path)
        written = tuple(path.name for path in changed)
        kept = tuple(path.name for path in new if path not in changed)
        yield SyncReport(written, kept, tuple(skipped))
        _record(new)
        for path in changed:
            clear(path, before.get(path))
            (place / path.name).rename(path)
    if changed:
        _say(f"  [OK] {len(changed)} skill folder(s) written → {folder}")


def _drop(chosen: Callable[[Path, Row], bool], owner: str | None = None) -> list[Path]:
    """Take back the recorded folders chosen, but for an owner only its share: the folder stays for the others."""
    left: dict[Path, Row] = {}
    gone: list[Path] = []
    for path, row in rows().items():
        if not chosen(path, row):
            continue
        rest = [name for name in row["owners"] if owner is not None and name != owner]
        if rest:
            left[path] = {**row, "owners": rest, "listed": sorted(_listing(row).intersection(rest))}
            continue
        if ours(path, row):
            clear(path, row)
            _say(f"  [RM] Removed managed skill: {path}")
        gone.append(path)
    _record(left, gone)
    return gone


def release(owner: str | None = None, keep: Collection[Path] = (), folder: Path | None = None) -> list[Path]:
    """Take back what this owner, or every one, had copied, in one folder or in all, but the paths to keep."""
    return _drop(
        lambda path, row: (
            path not in keep and (owner is None or owner in row["owners"]) and (folder is None or path.parent == folder)
        ),
        owner,
    )


def release_source(root: Path) -> list[Path]:
    """Take back every copy whose source lies under a folder that is no longer linked."""
    roots = {root, root.resolve()}
    return _drop(lambda _, row: any(Path(row["target"]).is_relative_to(place) for place in roots))


def _broken_links(folder: Path) -> list[Path]:
    links = _installer()._state_links()
    found = sorted(folder.iterdir()) if folder.is_dir() else []
    return [path for path in found if not path.exists() and _installed_link(path, links)]


def retire_links(folder: Path) -> list[Path]:
    """Remove what earlier versions linked into a folder once its copies stand, and drop the record of every skill link
    that is gone. A harness that shares the folder gets its copy at its own install."""
    links: dict[str, Row] = _installer()._state_links()
    earlier = {Path(path): row for path, row in links.items() if row.get("kind") == KIND and "digest" not in row}
    live = {path for path, row in earlier.items() if path.is_symlink() and ours(path, None, row)}
    stale = sorted({*_broken_links(folder), *(path for path in live if path.parent == folder)})
    for path in stale:
        path.unlink()
    _installer()._state_forget_links([*stale, *(path for path in earlier if path not in live)])
    return stale


def sync(names: Iterable[str], layer_roots: Sequence[Path], dst: Path, ledger_key: str) -> SyncReport:
    """Bring the skills of one owner in a folder in line with its layers: each a real copy, refreshed on a hash
    mismatch, and the ones it no longer ships gone. A folder or link nobody recorded is never touched."""
    found = resolve(names, layer_roots)
    with published(ledger_key, dst, {name: Wanted(source) for name, source in found.items()}) as report:
        pass
    stale = retire_links(dst)
    removed = [*release(ledger_key, {dst / name for name in found}, dst), *stale]
    return SyncReport(report.written, report.kept, report.skipped, tuple(sorted(path.name for path in removed)))


def verify(dst: Path) -> list[Path]:
    """The recorded copies of a folder that are missing or changed, and the installer's own links that lead nowhere."""
    damaged = [path for path, row in rows().items() if path.parent == dst and digest(path) != row["digest"]]
    return sorted({*damaged, *_broken_links(dst)})


def damaged() -> list[Path]:
    """What ``verify`` finds in every folder an install wrote to."""
    homes = {_installer().CLAUDE_HOME / KIND, Path.home() / ".claude" / KIND, *(path.parent for path in rows())}
    return sorted({path for home in homes for path in verify(home)})
