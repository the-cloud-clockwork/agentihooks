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
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from scripts.profiles import skill_folders

if TYPE_CHECKING:
    from scripts.doctrine.compile import Compiled
    from scripts.profiles.doctrine import Plan
    from scripts.targets import TargetAdapter

Row = dict[str, Any]
Dirs = list[tuple[str, Path]]
STAGE = ".agentihooks-stage-"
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


@contextmanager
def _stage(folder: Path) -> Generator[Path]:
    """A place beside the folder's own entries, on its file system, emptied of what a killed run left."""
    folder.mkdir(parents=True, exist_ok=True)
    for left in folder.glob(f"{STAGE}*"):
        shutil.rmtree(left)
    with tempfile.TemporaryDirectory(prefix=STAGE, dir=folder) as stage:
        yield Path(stage)


@contextmanager
def _published(owner: str, folder: Path, wanted: Mapping[str, Wanted]) -> Generator[None]:
    """Copy each wanted skill beside its place, and move the changed ones in once the block ends well."""
    ledger = _ledger()
    rows: list[Row] = []
    changed: list[Path] = []
    with _stage(folder) as stage:
        for name, skill in sorted(wanted.items()):
            path, row = folder / name, ledger.get(str(folder / name))
            if not _ours(path, row):
                _say(f"  [!!] skill '{name}' exists at {path} and agentihooks did not write it; skipping")
                continue
            skill_folders.copy(skill.source, stage / name, skill.listed)
            digest = skill_folders.digest(stage / name)
            owners = {owner, *(cast(list[str], row["owners"]) if row and "owners" in row else ())}
            rows.append({**_row(path, skill.source, "skills", digest, owners), "listed": skill.listed})
            if skill_folders.digest(path) != digest:
                changed.append(path)
        yield
        _record(rows)
        for path in changed:
            _clear(path, ledger.get(str(path)))
            (stage / path.name).rename(path)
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


def skills_home_of(home: Path) -> Path:
    """Where the installer keeps the skills of this home, whatever home the calling session has. A home rendered for a
    session, a Claude home and a Codex home of its own keep them inside."""
    from hooks.context.profile_chain import RENDER_STAMP
    from scripts.profiles.measure import PERSONAS
    from scripts.targets.codex_target import codex_home, codex_skills_home

    if not (home / RENDER_STAMP).is_file():
        if (home / PERSONAS["copilot"]).is_file():
            return _skills_home("copilot")
        if home.resolve() == codex_home({}).resolve():
            return codex_skills_home({})
    return home / "skills"


def _inline_neighbour(target: str, folder: Path) -> bool:
    """Whether another harness links its skills into the same folder."""
    from scripts.profiles import doctrine

    if target not in SHARING:
        return False
    _i = _installer()
    other = next(name for name in SHARING if name != target)
    chain = str(_i._global_record(_i._load_state(), other).get("profile") or "")
    if not chain or _skills_home(other) != folder:
        return False
    return doctrine.declared(_i._resolve_profile_chain(chain)) is None


@contextmanager
def _doctrine(home: Path, compiled: Plan, owner: str, start: Compiled | None = None) -> Generator[None]:
    """The compiled doctrine in the home for the time of the block, and for good once the block ends well."""
    from urllib.parse import quote

    from scripts.profiles import doctrine

    path = home / doctrine.DIR
    row = _ledger().get(str(path))
    with _stage(home) as stage:
        staged, last = stage / "new", stage / "last"
        doctrine.write(staged, compiled, home)
        if start is not None:
            rules = staged / doctrine.DIR / "rules"
            rules.mkdir()
            for name, text in start.path_rules.items():
                (rules / f"{quote(name.removeprefix('rule/'), safe='')}.md").write_text(text)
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


def _doctrine_path(adapter: TargetAdapter) -> Path:
    from scripts.profiles import doctrine

    return adapter.home() / doctrine.DIR


@dataclass(frozen=True)
class _Standing:
    """Stands in for a harness adapter: every step it does not define is the adapter's own."""

    adapter: TargetAdapter

    def __getattr__(self, name: str) -> Any:
        return getattr(self.adapter, name)


@dataclass(frozen=True)
class Disclosed(_Standing):
    """Installs a chain compiled into a plan. The skills move in last, once the persona that lists them is written."""

    dirs: Dirs
    compiled: Plan
    start: Compiled | None = None
    rule_layers: list[tuple[str, Path]] = field(default_factory=list)

    def _skills(self) -> dict[str, Wanted]:
        placed = self.compiled.placed
        return {
            doc.id.partition("/")[2]: Wanted(doc.skill, placed[doc.id] == "front")
            for doc in self.compiled.docs
            if doc.skill is not None
        }

    def install_features(self, subdir: str, layers: list[tuple[str, Path]], filter_fn: Callable[[Path], bool]) -> None:
        """The plan holds the layers' skills and rules, so the harness is left only what the operator placed by hand.
        Where a command becomes a skill folder, one a skill shares its name with stays out. Rules that are files of
        their own leave in install_persona, once the persona that holds them is written."""
        if subdir == "rules" and self.adapter.name not in SHARING:
            self.rule_layers.extend(layers)
            return
        taken = set(self._skills()) if subdir == "commands" and self.adapter.name in SHARING else set[str]()
        self.adapter.install_features(
            subdir,
            [] if subdir in ("skills", "rules") else layers,
            lambda path: filter_fn(path) and path.stem not in taken,
        )

    def install_persona(
        self,
        profile_dirs: Dirs,
        profile_chain: list[str],
        bundle_dir: Path | None,
        user_dir: Path | None = None,
        shared_dir: Path | None = None,
    ) -> None:
        from scripts.profiles import compiled as compiler
        from scripts.profiles import render
        from scripts.targets._common import reap_translated_commands

        target = self.adapter.name
        folder, wanted = _skills_home(target), self._skills()
        if _inline_neighbour(target, folder):
            wanted = {name: skill for name, skill in wanted.items() if skill.listed or not (folder / name).is_symlink()}
        if target in SHARING:
            reap_translated_commands(set(wanted), reason="a real skill now owns the name")
        placed = self.adapter.placed_rules()
        rules = [f"<!-- rule: {name} ({label}) -->\n{text.strip()}" for label, name, text in placed]
        own = ["# Rules\n\n" + "\n\n---\n\n".join(rules)] if rules else []
        parts = self.compiled.parts
        if target not in SHARING:
            parts = [part for part in parts if not part.startswith("# Rules for matching paths\n")]
        compiled = replace(self.compiled, parts=[*parts, *own])
        start = replace(self.start, role="\n\n".join([self.start.role, *own])) if self.start else None
        text = render.native_persona(start or compiled, self.dirs, self.adapter.markers)
        record = compiler.record(self.compiled, start) if start else self.compiled
        writer = self.adapter.write_instructions
        if target == "codex":
            from functools import partial

            from scripts.targets.codex_target import CodexAdapter

            writer = partial(cast(CodexAdapter, self.adapter).write_instructions, disclosed=True)
        with _published(target, folder, wanted), _doctrine(self.adapter.home(), record, target, start):
            writer(text, profile_chain)
        if target not in SHARING:
            from scripts.profiles.doctrine import path_rule

            layers = [("compiler", _doctrine_path(self.adapter) / "rules")] if start else self.rule_layers
            if layers:
                self.adapter.install_features(
                    "rules",
                    layers,
                    lambda path: (
                        path.is_file()
                        and path.suffix == ".md"
                        and path.name != "README.md"
                        and path_rule(path.read_text())
                    ),
                )
            else:
                from scripts.targets.claude_target import refresh_rule_files

                refresh_rule_files(self.adapter.home() / "rules", path_only=True)
        withdraw(target, {_doctrine_path(self.adapter), *(folder / name for name in wanted)})


@dataclass(frozen=True)
class Plain(_Standing):
    def install_persona(
        self,
        profile_dirs: Dirs,
        profile_chain: list[str],
        bundle_dir: Path | None,
        user_dir: Path | None = None,
        shared_dir: Path | None = None,
    ) -> None:
        from hooks.connectors import metadata
        from hooks.connectors.settings import selected
        from hooks.context.profile_chain import connectors

        self.adapter.install_persona(profile_dirs, profile_chain, bundle_dir, user_dir, shared_dir)
        metadata.write(self.adapter.home(), list(selected(connectors(profile_dirs), os.environ)))


@dataclass(frozen=True)
class Returned(Plain):
    """Installs an inline chain where a compiled one was: each part of the compiled output leaves as it is replaced."""

    def install_features(self, subdir: str, layers: list[tuple[str, Path]], filter_fn: Callable[[Path], bool]) -> None:
        if subdir == "skills":
            withdraw(self.adapter.name, {_doctrine_path(self.adapter)})
            _unlisted(_skills_home(self.adapter.name))
        self.adapter.install_features(subdir, layers, filter_fn)

    def install_persona(
        self,
        profile_dirs: Dirs,
        profile_chain: list[str],
        bundle_dir: Path | None,
        user_dir: Path | None = None,
        shared_dir: Path | None = None,
    ) -> None:
        super().install_persona(profile_dirs, profile_chain, bundle_dir, user_dir, shared_dir)
        withdraw(self.adapter.name)


def standing(adapter: TargetAdapter, dirs: Dirs) -> TargetAdapter | Disclosed | Returned | Plain:
    """What installs a chain: the adapter itself for an inline one, else its compiled output. The chain is compiled
    here, before anything is written; a faulty chain or a doctrine folder nobody recorded raises ValueError."""
    from scripts.profiles import render

    path = _doctrine_path(adapter)
    compiled = render.native_plan(dirs, adapter.home(), on=adapter.name != "copilot" and switched(dirs))
    if compiled is None:
        return Returned(adapter) if _folders() else Plain(adapter)
    if not _ours(path, _ledger().get(str(path))):
        raise ValueError(f"{path} exists and agentihooks did not write it; move it away and run init again")
    return Disclosed(adapter, dirs, compiled, render.native_start(dirs) if adapter.name != "copilot" else None)


def _resolve_disclosure(dirs: Sequence[tuple[str, Path]] = ()) -> bool:
    """Whether a chain starts with compiled doctrine: the last profile's own on or off, else the environment. A
    mapping of names leaves the value as it is."""
    import yaml

    from hooks import config
    from hooks.doctrine.schema import DoctrineError
    from scripts.profiles import doctrine

    enabled = config.AGENTIHOOKS_DISCLOSURE
    for name, root in dirs:
        path = root / "profile.yml"
        if not path.is_file():
            continue
        try:
            metadata: object = yaml.safe_load(path.read_text())
        except yaml.YAMLError as exc:
            raise DoctrineError(f"profile {name}: invalid disclosure metadata: {exc}") from exc
        if metadata is None:
            continue
        if not isinstance(metadata, dict):
            raise DoctrineError(f"profile {name}: disclosure metadata must be a mapping")
        if doctrine.KEY not in metadata:
            continue
        value = cast("dict[str, object]", metadata)[doctrine.KEY]
        found = doctrine.switch(value)
        if found is None and not isinstance(value, dict):
            fields = ", ".join(doctrine.FIELDS)
            raise DoctrineError(f"profile {name}: {doctrine.KEY} must be a mapping of {fields}, or on or off")
        enabled = enabled if found is None else found
    return enabled


switched = _resolve_disclosure


def installer(adapter: TargetAdapter, dirs: Dirs) -> TargetAdapter | Disclosed | Returned | Plain:
    """``standing`` for the init command: it ends the command where the chain cannot be installed."""
    try:
        return standing(adapter, dirs)
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        sys.exit(1)


def refresh(adapter: TargetAdapter) -> bool:
    """Compile the installed home of this harness again from its recorded chain; whether it is a disclosed one."""
    if _doctrine_path(adapter) not in _folders():
        return False
    _i = _installer()
    chain = str(_i._global_record(_i._load_state(), adapter.name).get("profile") or "")
    dirs = cast(Dirs, _i._resolve_complete_profile_chain(chain))
    found = standing(adapter, dirs)
    if not isinstance(found, Disclosed):
        return False
    with _i._sync_lock():
        found.install_persona(dirs, [name for name, _ in dirs], None)
    return True


def repair() -> None:
    """Write each damaged skill folder again from its source; one whose source is gone stays as it is."""
    for path, row in _folders().items():
        source = Path(row["target"])
        damaged = row["kind"] == "skills" and _ours(path, row) and skill_folders.digest(path) != row["digest"]
        if damaged and (source / skill_folders.SKILL_FILE).is_file():
            with _published(row["owners"][0], path.parent, {path.name: Wanted(source, row["listed"])}):
                pass
