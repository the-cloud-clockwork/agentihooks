"""The compiled output of a disclosed chain in a harness's own home: start persona, doctrine folder and skill folders.

The doctrine folder has a row with its digest among the installer's managed links; the skill cache keeps the record of
the skill folders. Only what such a row names, or a link the installer recorded, is ever replaced or removed; a folder
someone changed since is set aside, not deleted.
"""

from __future__ import annotations

import os
import shutil
import sys
from collections.abc import Callable, Collection, Generator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from scripts.profiles import skills_cache

if TYPE_CHECKING:
    from scripts.doctrine.compile import Compiled
    from scripts.profiles.doctrine import Plan
    from scripts.targets import TargetAdapter

Row = dict[str, Any]
Dirs = list[tuple[str, Path]]
SHARING = ("codex", "copilot")


def _installer() -> Any:
    from scripts.targets._common import _install_module  # pyright: ignore[reportPrivateUsage]

    return cast(Callable[[], Any], _install_module)()


def _say(line: str) -> None:
    _installer()._cprint(line)


def _ledger() -> dict[str, Row]:
    return cast(dict[str, Row], _installer()._state_links())


def _folders() -> dict[Path, Row]:
    """The doctrine folders an install wrote. Skill folders have their own record."""
    return {
        Path(link): row for link, row in _ledger().items() if "digest" in row and row.get("kind") != skills_cache.KIND
    }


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


def _withdraw_doctrine(owner: str | None = None) -> None:
    gone: list[Path] = []
    for path, row in _folders().items():
        if owner is not None and owner not in row["owners"]:
            continue
        if skills_cache.ours(path, row, row):
            skills_cache.clear(path, row)
            _say(f"  [RM] Removed managed folder: {path}")
        gone.append(path)
    _record([], gone)


def withdraw(owner: str | None = None) -> None:
    """Take back what this harness, or every one, had written here. A skill folder stays for as long as another
    harness owns it too."""
    skills_cache.release(owner)
    _withdraw_doctrine(owner)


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


@contextmanager
def _doctrine(home: Path, compiled: Plan, owner: str, start: Compiled | None = None) -> Generator[None]:
    """The compiled doctrine in the home for the time of the block, and for good once the block ends well."""
    from urllib.parse import quote

    from scripts.profiles import doctrine

    path = home / doctrine.DIR
    row = _ledger().get(str(path))
    with skills_cache.stage(home) as stage:
        staged, last = stage / "new", stage / "last"
        doctrine.write(staged, compiled, home)
        if start is not None:
            rules = staged / doctrine.DIR / "rules"
            rules.mkdir()
            for name, text in start.path_rules.items():
                (rules / f"{quote(name.removeprefix('rule/'), safe='')}.md").write_text(text)
        _record([_row(path, home, doctrine.DIR, skills_cache.digest(staged / doctrine.DIR), {owner})])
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
        if held and row is not None and skills_cache.digest(last) != row["digest"]:
            skills_cache.set_aside(last, doctrine.DIR)


def _name_skills(adapter: TargetAdapter, names: Collection[str]) -> None:
    from scripts.profiles import named_skills

    if adapter.name == "claude":
        named_skills.install(adapter.home(), names)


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

    def _deferred(self) -> set[str]:
        placed = self.compiled.placed
        return {
            doc.id.partition("/")[2]
            for doc in self.compiled.docs
            if doc.skill is not None and placed[doc.id] != "front"
        }

    def _by_name(self) -> bool:
        """Whether this home lists its deferred skills by name: a compiled Claude home without a package role."""
        from scripts.profiles import compiled as compiler

        return self.start is not None and self.adapter.name == "claude" and compiler.without_role(self.dirs)

    def _skills(self) -> dict[str, skills_cache.Wanted]:
        deferred = set[str]() if self._by_name() else self._deferred()
        return {
            (name := doc.id.partition("/")[2]): skills_cache.Wanted(doc.skill, name not in deferred)
            for doc in self.compiled.docs
            if doc.skill is not None
        }

    def install_features(self, subdir: str, layers: list[tuple[str, Path]], filter_fn: Callable[[Path], bool]) -> None:
        """The plan holds the layers' skills and rules, so the harness is left only what the operator placed by hand.
        Where a command becomes a skill folder, one a skill shares its name with stays out. Rules that are files of
        their own leave in install_persona, once the persona that holds them is written."""
        if subdir == "skills":
            from scripts.targets.codex_target import CodexAdapter

            if isinstance(self.adapter, CodexAdapter):
                self.adapter.install_local_skills(layers, filter_fn)
            return
        if subdir == "rules" and self.adapter.name not in SHARING:
            self.rule_layers.extend(layers)
            return
        taken = set(self._skills()) if subdir == "commands" and self.adapter.name in SHARING else set[str]()
        self.adapter.install_features(
            subdir, [] if subdir == "rules" else layers, lambda path: filter_fn(path) and path.stem not in taken
        )

    def persona(self) -> tuple[str, Compiled | None]:
        """The start text this install writes and the start it holds; one over the Claude limit raises ValueError."""
        from scripts.profiles import render

        placed = self.adapter.placed_rules()
        rules = [f"<!-- rule: {name} ({label}) -->\n{text.strip()}" for label, name, text in placed]
        own = ["# Rules\n\n" + "\n\n---\n\n".join(rules)] if rules else []
        parts = self.compiled.parts
        if self.adapter.name not in SHARING:
            parts = [part for part in parts if not part.startswith("# Rules for matching paths\n")]
        compiled = replace(self.compiled, parts=[*parts, *own])
        start = replace(self.start, role="\n\n".join([self.start.role, *own])) if self.start else None
        text = render.native_persona(start or compiled, self.dirs, self.adapter.markers)
        if start and self.adapter.name == "claude" and len(text) > render.START_CEILING:
            raise ValueError(
                f"the start text of {','.join(name for name, _ in self.dirs)} holds {len(text)} characters; "
                f"the limit of a compiled start text is {render.START_CEILING}"
            )
        return text, start

    def install_persona(
        self,
        profile_dirs: Dirs,
        profile_chain: list[str],
        bundle_dir: Path | None,
        user_dir: Path | None = None,
        shared_dir: Path | None = None,
    ) -> None:
        from scripts.profiles import compiled as compiler
        from scripts.targets._common import reap_translated_commands

        target = self.adapter.name
        folder, wanted = _skills_home(target), self._skills()
        if target in SHARING:
            reap_translated_commands(set(wanted), reason="a real skill now owns the name")
        text, start = self.persona()
        record = compiler.record(self.compiled, start) if start else self.compiled
        writer = self.adapter.write_instructions
        if target == "codex":
            from functools import partial

            from scripts.targets.codex_target import CodexAdapter

            writer = partial(cast(CodexAdapter, self.adapter).write_instructions, disclosed=True)
        with (
            skills_cache.published(target, folder, wanted) as report,
            _doctrine(self.adapter.home(), record, target, start),
        ):
            writer(text, profile_chain)
        _name_skills(self.adapter, self._deferred() - set(report.skipped) if self._by_name() else ())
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
        skills_cache.release(target, {folder / name for name in wanted})
        skills_cache.retire_links(folder)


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
        _name_skills(self.adapter, ())


@dataclass(frozen=True)
class Returned(Plain):
    """Installs an inline chain where a compiled one was. The doctrine leaves once the whole persona is written."""

    def install_persona(
        self,
        profile_dirs: Dirs,
        profile_chain: list[str],
        bundle_dir: Path | None,
        user_dir: Path | None = None,
        shared_dir: Path | None = None,
    ) -> None:
        super().install_persona(profile_dirs, profile_chain, bundle_dir, user_dir, shared_dir)
        _withdraw_doctrine(self.adapter.name)


def standing(adapter: TargetAdapter, dirs: Dirs) -> TargetAdapter | Disclosed | Returned | Plain:
    """What installs a chain: the adapter itself for an inline one, else its compiled output. The chain is compiled
    here, before anything is written; a faulty chain or a doctrine folder nobody recorded raises ValueError."""
    from scripts.profiles import render

    path = _doctrine_path(adapter)
    compiled = render.native_plan(dirs, adapter.home(), on=adapter.name != "copilot" and switched(dirs))
    if compiled is None:
        return Returned(adapter) if _folders() else Plain(adapter)
    row = _ledger().get(str(path))
    if not skills_cache.ours(path, row, row):
        raise ValueError(f"{path} exists and agentihooks did not write it; move it away and run init again")
    found = Disclosed(adapter, dirs, compiled, render.native_start(dirs) if adapter.name != "copilot" else None)
    found.persona()
    return found


def _resolve_disclosure(dirs: Sequence[tuple[str, Path]] = ()) -> bool:
    """The nearest declaration chooses its switch, or restores the environment for a mapping."""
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
        enabled = config.AGENTIHOOKS_DISCLOSURE if found is None else found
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
