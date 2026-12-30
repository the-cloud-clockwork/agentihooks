from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, cast

import yaml

from scripts.profiles import solo_links
from scripts.profiles.solo_documents import Document
from scripts.profiles.solo_links import RECORD, Link, Plan, Report
from scripts.profiles.solo_types import FOLDER, TARGETS, Profile, SoloError, write

CONFIG = f"{FOLDER}/config.yaml"
KEYS = {"path", "name", "targets"}
SKIPPED = {"node_modules", "__pycache__", "venv"}
HARNESS_FOLDERS = (".claude", ".codex", ".copilot", ".agents", ".agentihooks")
HARNESS_VARIABLES = ("CLAUDE_CONFIG_DIR", "CODEX_HOME", "COPILOT_HOME")

Entry = dict[str, Any]


def _refuse_global(into: Path) -> None:
    home = Path.home().resolve()
    named = [Path(os.environ[key]).expanduser().resolve() for key in HARNESS_VARIABLES if os.environ.get(key)]
    homes = [*(home / folder for folder in HARNESS_FOLDERS), *named]
    if home.is_relative_to(into) or any(into.is_relative_to(folder) for folder in homes):
        raise SoloError(f"{into} reaches every agent of this computer; a solo link goes into one repo or agent folder")


def _targets(value: Any, where: str) -> tuple[str, ...]:
    if value is None:
        return TARGETS
    named: list[Any] = cast(list[Any], value) if isinstance(value, list) else [value]
    if not named or any(target not in TARGETS for target in named):
        raise SoloError(f"{where}: targets must name {' or '.join(TARGETS)}, not {value}")
    return tuple(target for target in TARGETS if target in named)


def _entry(value: Any, where: str) -> Entry:
    if isinstance(value, str) and value:
        return {"path": value} if "/" in value or value.startswith((".", "~")) else {"name": value}
    if not isinstance(value, dict):
        raise SoloError(f"{where}: each profile is a path, a name, or a mapping with {', '.join(sorted(KEYS))}")
    entry = cast(Entry, value)
    if not (entry.get("path") or entry.get("name")) or set(entry) - KEYS:
        raise SoloError(f"{where}: a profile needs path or name and holds only {', '.join(sorted(KEYS))}")
    return entry


def read_config(into: Path) -> tuple[dict[str, Any], list[Entry]]:
    path = into / CONFIG
    if not path.is_file():
        return {}, []
    try:
        data: Any = yaml.safe_load(path.read_text()) or {}
    except yaml.YAMLError as error:
        raise SoloError(f"{path} is not valid YAML: {error}") from error
    rows: Any = cast(dict[str, Any], data).get("profiles") or [] if isinstance(data, dict) else None
    if not isinstance(rows, list):
        raise SoloError(f"{path}: profiles must be a list")
    return cast(dict[str, Any], data), [_entry(row, str(path)) for row in cast(list[Any], rows)]


def _write_config(into: Path, data: dict[str, Any], entries: list[Entry]) -> None:
    path = into / CONFIG
    rest = {key: value for key, value in data.items() if key != "profiles"}
    new = {**rest, "profiles": entries} if entries else rest
    if new == data:
        return
    if new:
        write(path, yaml.safe_dump(new, sort_keys=False).encode())
    else:
        path.unlink(missing_ok=True)


def _at(into: Path, entry: Entry) -> Path:
    return (into / FOLDER / Path(str(entry["path"])).expanduser()).resolve()


def _name(into: Path, entry: Entry) -> str:
    return str(entry.get("name") or _at(into, entry).name)


def _known(name: str) -> Path | None:
    from scripts import install

    return install._resolve_profile_dir(name)


def _profile(into: Path, entry: Entry) -> Profile:
    name = _name(into, entry)
    if name in ("", ".", "..") or Path(name).name != name:
        raise SoloError(f"{name} must be a plain name; pass --name")
    folder = _at(into, entry) if entry.get("path") else _known(name)
    if folder is None or not folder.is_dir():
        raise SoloError(f"profile {name} not found{f' at {folder}' if folder else ', give its path'}")
    if into.is_relative_to(folder):
        raise SoloError(f"{into} lies inside the profile {name} itself")
    return Profile(name, folder.resolve(), _targets(entry.get("targets"), name))


def _plan(into: Path, entries: list[Entry]) -> Plan:
    _refuse_global(into)
    profiles = [_profile(into, entry) for entry in entries]
    names = [profile.name for profile in profiles]
    if len(names) != len(set(names)):
        raise SoloError(f"{into / CONFIG} names a profile twice; give one of them another name")
    return solo_links.plan(into, profiles)


def _written(folder: Path, into: Path) -> str:
    roots = [parent for parent in (into, *into.parents) if (parent / ".git").exists()]
    if roots and folder.is_relative_to(roots[0]):
        return Path(os.path.relpath(folder, into / FOLDER)).as_posix()
    return str(folder)


def _refuse_clashes(plans: Sequence[Plan], force: bool) -> None:
    text = solo_links.clash_text(plans)
    if text and not force:
        raise SoloError(text)


def link(into: Path, what: str, name: str = "", target: str = "", force: bool = False) -> Report:
    folder = Path(what).expanduser()
    entry: Entry = {"path": _written(folder.resolve(), into)} if folder.is_dir() else {"name": what}
    if name and "path" not in entry:
        raise SoloError(f"{what} is no folder; --name goes with a path")
    if name and name != folder.resolve().name:
        entry["name"] = name
    if target:
        entry["targets"] = [target]
    data, entries = read_config(into)
    mine = _name(into, entry)
    kept = [_name(into, other) for other in entries]
    if mine in kept:
        entries[kept.index(mine)] = entry
    else:
        entries.append(entry)
    plan = _plan(into, entries)
    _refuse_clashes([plan], force)
    _write_config(into, data, entries)
    return solo_links.apply(plan)


def unlink(into: Path, name: str) -> Report:
    data, entries = read_config(into)
    kept = [entry for entry in entries if _name(into, entry) != name]
    plan = solo_links.plan_without(into, name)
    recorded = any(name in document.added for document in plan.record.documents.values())
    if len(kept) == len(entries) and not plan.drop and not recorded:
        raise SoloError(f"no solo link of a profile named {name} in {into}")
    _write_config(into, data, kept)
    return solo_links.apply(plan)


def find(top: Path) -> list[Path]:
    found: list[Path] = []
    for root, folders, _files in os.walk(top):
        folders[:] = sorted(name for name in folders if not name.startswith(".") and name not in SKIPPED)
        if any((Path(root) / name).is_file() for name in (CONFIG, RECORD)):
            found.append(Path(root))
    return found


def _try_plan(into: Path) -> Plan | str:
    try:
        return _plan(into, read_config(into)[1])
    except SoloError as error:
        return f"{into}: {error}"


def init_here(top: Path, force: bool = False) -> list[Report]:
    _refuse_global(top)
    folders = find(top)
    if not folders:
        raise SoloError(f"no {CONFIG} in {top} or below it; agentihooks link-profile link PATH --solo writes one")
    with ThreadPoolExecutor(solo_links.WORKERS) as pool:
        tried = list(pool.map(_try_plan, folders))
        problems = [found for found in tried if isinstance(found, str)]
        if problems:
            raise SoloError("nothing was changed:\n  " + "\n  ".join(problems))
        plans = [found for found in tried if isinstance(found, Plan)]
        _refuse_clashes(plans, force)
        return list(pool.map(solo_links.apply, plans))


def _sign(link: Link) -> str:
    return "written from" if link.sha else "->"


def _state(into: Path, link: Link) -> str:
    if not Path(link.to).exists():
        return " [SOURCE MISSING]"
    if not solo_links.holds(into, link):
        return " [CHANGED BY HAND]" if os.path.lexists(into / link.at) else " [MISSING]"
    return " [OUTDATED]" if link.sha and solo_links.sha_of(Path(link.to)) != link.sha else ""


def _keys(document: Document, profile: str = "") -> str:
    rows = [row for name, found in document.added.items() if not profile or name == profile for row in found]
    return ", ".join(dict.fromkeys(".".join(row["at"]) for row in rows))


def _show(report: Report) -> None:
    worn = {link.profile for link in report.links} | {n for change in report.documents for n in change.after.added}
    names = ", ".join(sorted(worn)) or "no profile"
    kept = len(report.links) - len(report.made)
    print(f"[OK] {report.into}: {names}; {len(report.made)} linked, {kept} kept, {len(report.dropped)} removed")
    for made in report.made:
        print(f"  + {made.at} {_sign(made)} {made.to}")
    for gone in report.dropped:
        print(f"  - {gone.at}")
    for change in report.documents:
        if change.changed:
            print(f"  ~ {change.at}: {_keys(change.after) or 'taken out'}")
        for key in change.kept:
            print(f"  = {change.at} keeps its own {key}")
    for left in report.left:
        print(f"  ! {left.at} was changed by hand and stays")
    for backup in report.backups:
        print(f"  the folder's own file is kept at {report.into / backup}")


def _list(into: Path) -> None:
    entries = read_config(into)[1]
    record = solo_links.read_record(into)
    links = record.links.values()
    worn = {link.profile for link in links} | {n for document in record.documents.values() for n in document.added}
    if not entries and not worn:
        print(f"No solo links in {into}")
    for name in sorted({_name(into, entry) for entry in entries} | worn):
        print(name)
        for link in links:
            if link.profile == name:
                print(f"  {link.at} {_sign(link)} {link.to}{_state(into, link)}")
        for at, document in record.documents.items():
            if name in document.added:
                print(f"  {at} holds {_keys(document, name)}")
    current = _try_plan(into)
    if isinstance(current, str):
        print(f"[!!] {current}")
    elif current.make or current.drop or any(change.changed for change in current.documents.values()):
        print("Not up to date: run agentihooks init --here")


def takes(argv: Sequence[str]) -> bool:
    return (argv[:1] == ["link-profile"] and "--solo" in argv) or (argv[:1] == ["init"] and "--here" in argv)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="agentihooks")
    commands = parser.add_subparsers(dest="command", required=True)
    links = commands.add_parser("link-profile", help="Link a profile into one repo or agent folder only")
    links.add_argument("action", choices=["link", "unlink", "list"])
    links.add_argument("profile", nargs="?", default="", help="link: a path or a known name; unlink: the name")
    links.add_argument("--solo", action="store_true", help="Work in one folder; the global install stays as it is")
    links.add_argument("--into", default=".", metavar="DIR", help="The repo or agent folder (default: this folder)")
    links.add_argument("--target", choices=TARGETS, default="", help="Link for one harness (default: both)")
    links.add_argument("--name", default="", help="Another name for the profile (default: its folder's name)")
    links.add_argument("--force", action="store_true", help="Move a file in the way into a backup and link over it")
    here = commands.add_parser("init", help=f"Apply {CONFIG} of this folder and of every folder below it")
    here.add_argument("--here", action="store_true", help="Work in this folder; the global install stays as it is")
    here.add_argument("--force", action="store_true", help="Move a file in the way into a backup and link over it")
    return parser


def _run(args: argparse.Namespace) -> None:
    if args.command == "init":
        for report in init_here(Path.cwd().resolve(), args.force):
            _show(report)
        return
    into = Path(args.into).expanduser().resolve()
    if not into.is_dir():
        raise SoloError(f"{into} is not a folder")
    if args.action == "list":
        _list(into)
        return
    if not args.profile:
        raise SoloError(f"{args.action} needs a profile")
    change: Callable[[], Report] = (
        (lambda: link(into, args.profile, args.name, args.target, args.force))
        if args.action == "link"
        else (lambda: unlink(into, args.profile))
    )
    _show(change())


def main(argv: Sequence[str]) -> int:
    args = _parser().parse_args(argv)
    try:
        _run(args)
    except (SoloError, OSError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1
    return 0
