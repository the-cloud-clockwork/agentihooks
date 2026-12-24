"""The compiled output of a disclosed chain in a harness's own home: start persona, doctrine folder and skill folders.

Every folder written here has a row with its digest among the installer's managed links. Only what such a row names, or
a link the installer recorded, is ever replaced or removed; a folder someone changed since is set aside, not deleted.
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import uuid
from collections.abc import Callable, Collection, Generator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from scripts.profiles import skill_folders

if TYPE_CHECKING:
    from scripts.profiles.doctrine import Plan
    from scripts.targets import TargetAdapter

Row = dict[str, Any]
Dirs = list[tuple[str, Path]]
STAGE = ".agentihooks-"
SET_ASIDE = "set-aside"
SHARING = ("codex", "copilot")


def _installer() -> Any:
    from scripts.targets._common import _install_module  # pyright: ignore[reportPrivateUsage]

    return cast(Callable[[], Any], _install_module)()


def _say(line: str) -> None:
    _installer()._cprint(line)


def _ledger() -> dict[str, Row]:
    return cast(dict[str, Row], _installer()._state_links())


def _folders() -> dict[Path, Row]:
    return {Path(link): row for link, row in _ledger().items() if "digest" in row}


def _record(rows: Sequence[Row], gone: Collection[Path] = ()) -> None:
    if not rows and not gone:
        return
    _i = _installer()
    state = _i._load_state()
    replaced = {row["link"] for row in rows} | {str(path) for path in gone}
    kept = [row for row in _ledger().values() if row["link"] not in replaced]
    state[_i._LINKS_KEY] = sorted([*kept, *rows], key=lambda row: row["link"])
    _i._save_state(state)


def _row(path: Path, source: Path, kind: str, digest: str, owners: Collection[str]) -> Row:
    now = datetime.now(timezone.utc).isoformat()
    row = {"link": str(path), "target": str(source), "kind": kind, "digest": digest, "owners": sorted(owners)}
    return {**row, "recorded_at": now}


def _ours(path: Path, row: Row | None) -> bool:
    """Whether the path is free, the link the installer recorded, or a folder written here."""
    if path.is_symlink():
        return row is not None and os.readlink(path).rstrip("/") == str(row.get("target", "")).rstrip("/")
    return not path.exists() or (row is not None and "digest" in row)


def _set_aside(path: Path, name: str) -> None:
    kept = (
        _installer().AGENTIHOOKS_STATE_DIR / SET_ASIDE / f"{datetime.now():%Y%m%d%H%M%S}-{uuid.uuid4().hex[:6]}-{name}"
    )
    kept.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(path, kept)
    _say(f"  [!!] {name} was changed after it was installed: the changed copy is kept at {kept}")


def _clear(path: Path, row: Row | None) -> None:
    """Empty a path that is ours, keeping a copy that no longer matches its row."""
    if path.is_symlink():
        path.unlink()
    elif path.exists():
        if row is not None and skill_folders.digest(path) == row["digest"]:
            shutil.rmtree(path)
        else:
            _set_aside(path, path.name)


@dataclass(frozen=True)
class Wanted:
    source: Path
    listed: bool


def _publish(owner: str, folder: Path, wanted: Mapping[str, Wanted]) -> None:
    """Write each wanted skill as a folder of its own. All are copied beside their place before one is moved in."""
    ledger = _ledger()
    folder.mkdir(parents=True, exist_ok=True)
    rows: list[Row] = []
    changed: list[Path] = []
    with tempfile.TemporaryDirectory(prefix=STAGE, dir=folder) as stage:
        for name, skill in sorted(wanted.items()):
            path, row = folder / name, ledger.get(str(folder / name))
            if not _ours(path, row):
                _say(f"  [!!] skill '{name}' exists at {path} and agentihooks did not write it; skipping")
                continue
            skill_folders.copy(skill.source, Path(stage, name), skill.listed)
            digest = skill_folders.digest(Path(stage, name))
            owners = {owner, *(cast(list[str], row["owners"]) if row and "owners" in row else ())}
            rows.append({**_row(path, skill.source, "skills", digest, owners), "listed": skill.listed})
            if skill_folders.digest(path) != digest:
                changed.append(path)
        _record(rows)
        for path in changed:
            _clear(path, ledger.get(str(path)))
            Path(stage, path.name).rename(path)
    if changed:
        _say(f"  [OK] {len(changed)} skill folder(s) written → {folder}")


def withdraw(owner: str | None = None, keep: Collection[Path] = ()) -> None:
    """Take back what this harness, or every one, had written here, but the paths to keep. A folder stays for as long
    as another harness owns it too."""
    rows: list[Row] = []
    gone: list[Path] = []
    for path, row in _folders().items():
        if path in keep or (owner is not None and owner not in row["owners"]):
            continue
        rest = [name for name in row["owners"] if owner is not None and name != owner]
        if rest:
            rows.append({**row, "owners": rest})
            continue
        if _ours(path, row):
            _clear(path, row)
            _say(f"  [RM] Removed managed folder: {path}")
        gone.append(path)
    _record(rows, gone)


def _unlisted(folder: Path) -> None:
    """Take back the folders without a skill file, which would hide a skill from an install that links it."""
    found = {path: row for path, row in _folders().items() if path.parent == folder and row.get("listed") is False}
    for path, row in found.items():
        if _ours(path, row):
            _clear(path, row)
    _record([], list(found))


def _skills_home(target: str) -> Path:
    from scripts.targets._common import agents_skills_home
    from scripts.targets.codex_target import codex_skills_home

    if target == "claude":
        return cast(Path, _installer().CLAUDE_HOME) / "skills"
    return codex_skills_home() if target == "codex" else agents_skills_home()


def _inline_neighbour(target: str, folder: Path) -> bool:
    """Whether another harness links its skills into the same folder."""
    from scripts.profiles import doctrine

    _i = _installer()
    state = _i._load_state()
    for other in SHARING if target in SHARING else ():
        chain = str(_i._global_record(state, other).get("profile") or "")
        if other != target and chain and _skills_home(other) == folder:
            return doctrine.declared(_i._resolve_profile_chain(chain)) is None
    return False


@contextmanager
def _doctrine(home: Path, compiled: Plan, owner: str) -> Generator[None]:
    """The compiled doctrine in the home for the time of the block, and for good once the block ends well."""
    from scripts.profiles import doctrine

    path = home / doctrine.DIR
    row = _ledger().get(str(path))
    home.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=STAGE, dir=home) as stage:
        staged, last = Path(stage, "new"), Path(stage, "last")
        doctrine.write(staged, compiled, home)
        _record([_row(path, home, doctrine.DIR, skill_folders.digest(staged / doctrine.DIR), {owner})])
        held = path.exists()
        if held:
            path.rename(last)
        (staged / doctrine.DIR).rename(path)
        try:
            yield
        except BaseException:
            shutil.rmtree(path)
            if held:
                last.rename(path)
            _record([row] if row else [], [] if row else [path])
            raise
        if held and row is not None and skill_folders.digest(last) != row["digest"]:
            _set_aside(last, doctrine.DIR)


@dataclass(frozen=True)
class Disclosed:
    """A harness adapter whose feature and persona steps install a chain compiled into a plan."""

    adapter: TargetAdapter
    dirs: Dirs
    compiled: Plan

    def __getattr__(self, name: str) -> Any:
        return getattr(self.adapter, name)

    def install_features(self, subdir: str, layers: list[tuple[str, Path]], filter_fn: Callable[[Path], bool]) -> None:
        """The plan holds the layers' skills and rules, so the harness is left only what the operator placed by hand."""
        if subdir == "skills":
            self._install_skills()
        compiled = subdir in ("skills", "rules")
        self.adapter.install_features(subdir, [] if compiled else layers, filter_fn)

    def _install_skills(self) -> None:
        from scripts.targets._common import reap_translated_commands

        target = self.adapter.name
        folder = _skills_home(target)
        found = {doc.id.partition("/")[2]: doc for doc in self.compiled.docs if doc.skill is not None}
        wanted = {
            name: Wanted(cast(Path, doc.skill), self.compiled.placed[doc.id] == "front") for name, doc in found.items()
        }
        if _inline_neighbour(target, folder):
            wanted = {name: skill for name, skill in wanted.items() if skill.listed or not (folder / name).is_symlink()}
        if target in SHARING:
            reap_translated_commands(set(wanted), reason="a real skill now owns the name")
        _publish(target, folder, wanted)
        withdraw(target, {self._doctrine_path(), *(folder / name for name in wanted)})

    def _doctrine_path(self) -> Path:
        from scripts.profiles import doctrine

        return self.adapter.home() / doctrine.DIR

    def install_persona(
        self,
        profile_dirs: Dirs,
        profile_chain: list[str],
        bundle_dir: Path | None,
        user_dir: Path | None = None,
        shared_dir: Path | None = None,
    ) -> None:
        from scripts.profiles import render

        placed: list[tuple[str, str, str]] = getattr(self.adapter, "_pending_rules", [])
        rules = [f"<!-- rule: {name} ({label}) -->\n{text.strip()}" for label, name, text in placed]
        own = ["# Rules\n\n" + "\n\n---\n\n".join(rules)] if rules else []
        compiled = replace(self.compiled, parts=[*self.compiled.parts, *own])
        text = render.native_persona(compiled, self.dirs, self.adapter.markers)
        with _doctrine(self.adapter.home(), self.compiled, self.adapter.name):
            self.adapter.write_instructions(text, profile_chain)


def installer(adapter: TargetAdapter, dirs: Dirs) -> TargetAdapter | Disclosed:
    """What installs a chain's features and persona: the adapter itself, or its compiled output when the chain declares
    disclosure. The chain is compiled here, before the install writes anything, so a faulty one changes nothing."""
    from scripts.profiles import doctrine, render

    home = adapter.home()
    path = home / doctrine.DIR
    try:
        compiled = render.native_plan(dirs, home)
        if compiled is not None and not _ours(path, _ledger().get(str(path))):
            raise ValueError(f"{path} exists and agentihooks did not write it; move it away and run init again")
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        sys.exit(1)
    if compiled is not None:
        return Disclosed(adapter, dirs, compiled)
    withdraw(adapter.name)
    _unlisted(_skills_home(adapter.name))
    return adapter


def refresh(adapter: TargetAdapter) -> bool:
    """Compile the installed home of this harness again from its recorded chain; whether it is a disclosed one."""
    from scripts.profiles import doctrine

    if adapter.home() / doctrine.DIR not in _folders():
        return False
    _i = _installer()
    chain = str(_i._global_record(_i._load_state(), adapter.name).get("profile") or "")
    dirs = cast(Dirs, _i._resolve_complete_profile_chain(chain))
    if doctrine.declared(dirs) is None:
        return False
    found = installer(adapter, dirs)
    found.install_features("skills", [], lambda _path: False)
    found.install_persona(dirs, [name for name, _ in dirs], None)
    return True


def repair() -> None:
    """Write each damaged skill folder again from its source; one whose source is gone stays as it is."""
    for path, row in _folders().items():
        source = Path(row["target"])
        damaged = row["kind"] == "skills" and _ours(path, row) and skill_folders.digest(path) != row["digest"]
        if damaged and (source / skill_folders.SKILL_FILE).is_file():
            _publish(row["owners"][0], path.parent, {path.name: Wanted(source, row["listed"])})
