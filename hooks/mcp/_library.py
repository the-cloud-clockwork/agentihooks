"""What a caller's profile home serves over MCP, read once per version of the home and kept for the homes last asked for.

Rendered homes keep digests and paths. Source-backed homes also keep the compiled doctrine snapshot.
"""

from __future__ import annotations

import asyncio
import hashlib
import threading
from collections import OrderedDict
from collections.abc import Iterable, Iterator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from hooks.common import log  # pyright: ignore[reportUnknownVariableType]
from hooks.context import profile_chain
from hooks.mcp._session import TARGET, caller_value
from scripts.profiles import doctrine
from scripts.profiles.sidecar import DoctrineError

if TYPE_CHECKING:
    from fastmcp.skills import SkillManifest

HOMES_KEPT = 16
SKILL = "skill/"
SKILL_FILE = "SKILL.md"
PACKAGES = "node_modules"
THROWAWAY = "throwaway"
OWN_HOME: dict[str, str] = dict(zip(("claude", "codex", "copilot"), doctrine.HOMES, strict=True))
UNREADABLE = (LookupError, OSError, TypeError, ValueError)
Stamp = frozenset[tuple[str, int, int]]


@dataclass(frozen=True)
class Document:
    id: str
    group: str
    description: str
    place: str
    etag: str
    size: int
    digest: str
    triggers: tuple[str, ...]
    roles: tuple[str, ...]
    paths: tuple[str, ...] = ()
    content: tuple[str, ...] = ()


@dataclass(frozen=True)
class Skill:
    folder: Path
    manifest: SkillManifest


@dataclass(frozen=True)
class Home:
    root: Path
    index: Stamp
    files: Stamp
    watched: tuple[Path, ...]
    instructions: str
    documents: Mapping[str, Document]
    assets: Mapping[str, Path]
    skills: Mapping[str, Skill]
    role: str
    connectors: frozenset[str]
    reloaded: str
    throwaway: bool
    served: str = ""
    source_texts: Mapping[str, str] | None = None
    source_aliases: Mapping[str, Sequence[str]] | None = None


def etag(content: str | bytes) -> str:
    data = content.encode() if isinstance(content, str) else content
    return "sha256:" + hashlib.sha256(data).hexdigest()


def _stamp(paths: Iterable[Path]) -> Stamp:
    found = ((path, path.stat()) for path in paths)
    return frozenset((str(path), stat.st_mtime_ns, stat.st_size) for path, stat in found)


def _index(root: Path) -> Stamp:
    from hooks.connectors.metadata import FILE

    paths = (root / doctrine.DIR / doctrine.INDEX, root / FILE)
    return _stamp([path for path in paths if path.is_file()])


def _walk(folder: Path) -> Iterator[Path]:
    """Everything below a folder, less the node packages installed in it."""
    if folder.is_file():
        yield folder
        return
    for base, folders, files in folder.walk():
        folders[:] = [name for name in folders if name != PACKAGES]
        yield from (base / name for name in (*folders, *files))


def file_stamp(folders: Sequence[Path]) -> Stamp:
    return _stamp(path for folder in folders for path in _walk(folder) if path.is_file())


def role_in(chain: Iterable[str]) -> str:
    """The first role a chain of profiles names, "" when it names none."""
    names = (name.removeprefix(profile_chain.PACKAGE_PREFIX) for name in chain)
    return next((name for name in names if name and (profile_chain.PACKAGE_ROLES / name / "profile.yml").is_file()), "")


def _role(root: Path) -> str:
    return role_in(profile_chain.rendered_chain(root))


def _assets(root: Path, sections: Mapping[str, Mapping[str, Any]]) -> dict[str, Path]:
    kept = (root / doctrine.DIR / "assets").resolve()
    found: dict[str, Path] = {}
    for doc_id, section in sections.items():
        for name, file in cast(dict[str, str], section["assets"]).items():
            path = (root / file).resolve()
            if not path.is_relative_to(kept):
                raise DoctrineError(f"invalid doctrine asset for {doc_id}")
            found[f"{doc_id}/{name}"] = path
    return found


def _manifest(folder: Path) -> SkillManifest:
    """The front matter of a skill folder and the digest of each file, read in pieces and never held whole.

    The library's own reader keeps every file of the folder in memory at once, and the thread that read it keeps the
    room after.
    """
    from fastmcp.skills import Skill as Source
    from fastmcp.skills import SkillFile, SkillManifest

    files: dict[str, SkillFile] = {}
    for path in sorted(_walk(folder)):
        if path.is_symlink() or not (path.is_dir() or path.is_file()):
            raise ValueError(f"holds {path.name}, which is no plain file")
        if path.is_file():
            with path.open("rb") as file:
                digest = hashlib.file_digest(file, "sha256").hexdigest()
                files[path.relative_to(folder).as_posix()] = SkillFile(digest=f"sha256:{digest}", size=file.tell())
    head = Source.from_files({SKILL_FILE: (folder / SKILL_FILE).read_bytes()}).manifest.frontmatter
    return SkillManifest(frontmatter=head, files=files)


def read_skills(folders: Mapping[str, Path]) -> Iterator[tuple[str, Skill]]:
    for name, folder in folders.items():
        try:
            manifest = _manifest(folder)
            if not manifest.frontmatter.name == name == folder.name:
                raise ValueError(f"names itself {manifest.frontmatter.name} in {folder.name}")
        except (OSError, ValueError) as exc:
            log("MCP skill not served", {"skill": name, "reason": type(exc).__name__})
            continue
        yield name, Skill(folder, manifest)


def _served(home: Home) -> str:
    """What a client can list or read of the home, as one digest: files written again with the same content keep it."""
    assets = {key: etag(file.read_bytes()) if file.is_file() else "" for key, file in home.assets.items()}
    skills = {name: skill.manifest for name, skill in home.skills.items()}
    connectors = sorted(home.connectors)
    return etag(repr((home.instructions, dict(home.documents), assets, skills, home.role, connectors)))


def _load(root: Path, reloaded: str) -> Home:
    from hooks.connectors import metadata
    from hooks.connectors.settings import settings
    from scripts.mcp_serving.lifespan import source_home

    index = _index(root)
    keeps_doctrine = (root / doctrine.DIR / doctrine.INDEX).is_file()
    if not keeps_doctrine and metadata.read(root) is None:
        raise FileNotFoundError("the home has no doctrine or connector metadata")
    record: dict[str, Any] = doctrine.record(root) if keeps_doctrine else {"docs": []}
    texts: dict[str, str] = doctrine.texts(root) if keeps_doctrine else {}
    sidecar = cast(dict[str, Any], record.get("sidecar") or {})
    sections = cast(dict[str, dict[str, Any]], sidecar.get("sections") or {})
    documents: dict[str, Document] = {}
    for row in cast(list[dict[str, str]], record["docs"]):
        key, text, section = row["id"], texts[row["id"]], sections.get(row["id"], {})
        documents[key] = Document(
            key,
            row["group"],
            row["description"],
            row["place"],
            etag(text),
            len(text),
            section.get("digest", ""),
            tuple(section.get("triggers", ())),
            tuple(section.get("roles", ())),
            tuple(section.get("paths", ())),
            tuple(section.get("content", ())),
        )
    names = [key.removeprefix(SKILL) for key in documents if key.startswith(SKILL)]
    folders = {name: doctrine.skill_folder(root, name).resolve() for name in names}
    watched = (root / doctrine.DIR / "docs", root / doctrine.DIR / "assets", *folders.values())
    home = source_home(
        Home(
            root=root,
            index=index,
            files=file_stamp(watched),
            watched=watched,
            instructions=str(sidecar.get("instructions", "")),
            documents=documents,
            assets=_assets(root, sections),
            skills=dict(read_skills(folders)),
            role=_role(root),
            connectors=frozenset(settings(root)),
            reloaded=reloaded,
            throwaway=THROWAWAY in record,
        )
    )
    return replace(home, served=_served(home))


def texts(root: Path) -> Mapping[str, str]:
    home = LIBRARY.home(root)
    return home.source_texts if home.source_texts is not None else doctrine.texts(root)


def read(root: Path, id: str) -> str:
    home = LIBRARY.home(root)
    if home.source_texts is None:
        return doctrine.read(root, id)
    names = {name for doc in home.documents.values() for name in (doc.id, doc.group)}
    key = doctrine.resolve(id, names, home.source_aliases or {})
    if key in home.source_texts:
        return home.source_texts[key]
    return "".join(home.source_texts[doc.id] for doc in home.documents.values() if doc.group == key)


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S UTC")


def _current(held: Home) -> bool:
    try:
        return held.index == _index(held.root) and held.files == file_stamp(held.watched)
    except OSError:
        return False


def _moved(root: Path, index: Stamp) -> bool:
    """Whether the index changed or went away; one replaced at this moment is looked at again in the next round."""
    try:
        return _index(root) != index
    except OSError:
        return False


class Library:
    """The homes last asked for, safe to ask from any thread. One thread reads them all: each thread that reads a home
    keeps the memory it needed for that. A home that lost its place is read again only when its index or a source
    layer moved."""

    def __init__(self, kept: int = HOMES_KEPT) -> None:
        self._kept = kept
        self._homes: OrderedDict[Path, Home] = OrderedDict()
        self._left: dict[Path, tuple[Stamp, str]] = {}
        self._lock = threading.Lock()
        self._changed: set[Path] = set()
        self._reader = ThreadPoolExecutor(1, "mcp-homes")

    def _read(self, root: Path, reloaded: str) -> Home:
        return self._reader.submit(_load, root, reloaded).result()

    def _replaced(self, held: Home, fresh: Home) -> Home:
        """The fresh reading of a held home, noted as a change when it serves something else."""
        if fresh.served == held.served:
            return replace(fresh, reloaded=held.reloaded)
        self._changed.add(held.root)
        return fresh

    def home(self, root: Path) -> Home:
        """The home as its index stands now. A throwaway home is read for each request and never kept."""
        with self._lock:
            held = self._homes.get(root)
            if held is None:
                held = self._read(root, "")
                if held.throwaway:
                    return held
            elif held.index != _index(root):
                held = self._replaced(held, self._read(root, _now()))
            self._homes[root] = held
            self._homes.move_to_end(root)
            _, left = self._left.pop(root, (held.index, held.served))
            if left != held.served:
                self._changed.add(root)
            while len(self._homes) > self._kept:
                gone, dropped = self._homes.popitem(last=False)
                self._left[gone] = (dropped.index, dropped.served)
            return held

    def _reload(self, held: Home) -> None:
        """Read a changed home again; callers are answered meanwhile, and what one of them read since then stays."""
        root = held.root
        try:
            fresh = self._read(root, _now())
        except UNREADABLE as exc:
            log("MCP home not reloaded", {"home": str(root), "reason": type(exc).__name__})
            if (root / doctrine.DIR / doctrine.INDEX).is_file():
                return
            fresh = None
        with self._lock:
            if self._homes.get(root) is not held:
                return
            if fresh is None:
                self._changed.add(root)
                del self._homes[root]
            else:
                self._homes[root] = self._replaced(held, fresh)

    def _look_again(self, root: Path, left: tuple[Stamp, str]) -> None:
        """Compare a home that lost its place with what it served, and keep no more of it than that."""
        try:
            fresh = self._read(root, "")
        except UNREADABLE:
            if (root / doctrine.DIR / doctrine.INDEX).is_file():
                return
            fresh = None
        with self._lock:
            if self._left.get(root) is not left:
                return
            if fresh is None or fresh.served != left[1]:
                self._changed.add(root)
            if fresh is None:
                del self._left[root]
            else:
                self._left[root] = (fresh.index, fresh.served)

    def reread(self, touched: frozenset[Path] = frozenset()) -> None:
        """Reload each kept home whose files changed. Touched names the homes whose source layers moved, which the
        index of a home that lost its place does not show.

        A home that cannot be read whole, as while it is being written, stays as it was until a later call reads it.
        """
        with self._lock:
            homes = list(self._homes.values())
            gone = list(self._left.items())
        for held in homes:
            if not _current(held):
                self._reload(held)
        for root, left in gone:
            if root in touched or _moved(root, left[0]):
                self._look_again(root, left)

    def refresh(self, touched: frozenset[Path] = frozenset()) -> frozenset[Path]:
        """Reread the homes; those that serve something else or went away since the last call."""
        self.reread(touched)
        with self._lock:
            changed, self._changed = frozenset(self._changed), set()
            return changed

    def roots(self) -> frozenset[Path]:
        with self._lock:
            return frozenset(self._homes) | frozenset(self._left)

    def notice(self, root: Path) -> dict[str, str]:
        """What an answer adds once the home changed under this server, for a client that hears no notification."""
        when = self.home(root).reloaded
        return {"notice": f"this home changed on disk at {when}: read again what you read before"} if when else {}


LIBRARY = Library()


def _named() -> dict[str, str]:
    """The home variables the caller sends.

    A session inherits the home variable of a harness it was started from, so a caller that names its own harness is
    answered from that harness's variable only.
    """
    own = OWN_HOME.get(caller_value(TARGET))
    return {name: caller_value(name) for name in ([own] if own else doctrine.HOMES)}


def caller_root() -> Path | None:
    """The profile home the caller names, None when it names none that keeps doctrine."""
    return doctrine.session_home(_named())


def named_homes() -> frozenset[Path]:
    """Every home the caller names, one that is only being written too."""
    return frozenset(Path(value) for value in _named().values() if value)


async def caller_home() -> Home | None:
    root = caller_root()
    return None if root is None else await asyncio.to_thread(LIBRARY.home, root)
