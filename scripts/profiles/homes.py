import glob
import hashlib
import json
import os
import secrets
import shutil
import tempfile
import time
from contextlib import suppress
from pathlib import Path
from typing import Any

from hooks.context import profile_chain
from scripts import owned_launches
from scripts.profiles import binding

HOMES, CURRENT = ".homes", "current"
MANAGED = "@swarm-brain"
ROLLOUTS = ".rollouts"
RECORDS = ".records"
CODEX_ROLLOUTS = ("sessions", "archived_sessions")
GRACE_SECONDS = 600
PROC = Path("/proc")


def _linked(home: Path) -> list[Path]:
    """The home a claude ai slot folder links to: it stays while a session runs in the slot."""
    try:
        source = json.loads((home / binding.FILE).read_text()).get(binding.SOURCE)
    except (OSError, ValueError):
        return []
    return [Path(source).resolve()] if isinstance(source, str) else []


def live_homes(proc: Path = PROC) -> list[Path]:
    found: list[Path] = []
    for entry in proc.iterdir():
        if not entry.name.isdigit():
            continue
        try:
            raw = (entry / "environ").read_bytes()
        except OSError:
            continue
        for item in raw.split(b"\0"):
            key, _, value = item.partition(b"=")
            if key.decode(errors="replace") in binding.HOMES.values() and value:
                home = Path(value.decode(errors="replace")).resolve()
                found += [home, *_linked(home)]
    return found


def _homes(root: Path, name: str) -> Path:
    return root / HOMES / name


def _pointer(root: Path, seat: str) -> Path:
    name, managed, _ = seat.partition(MANAGED)
    return _homes(root, name) / f"{CURRENT}{managed}"


def newest(root: Path, seat: str) -> Path:
    """The link to the newest home of a seat; a swarm seat without a home of its own reads the plain one."""
    own = _pointer(root, seat)
    return own if own.is_dir() else _homes(root, seat.removesuffix(MANAGED)) / CURRENT


def current(root: Path, seat: str) -> Path | None:
    pointer = newest(root, seat)
    if pointer.is_dir():
        return pointer.resolve()
    legacy = root / seat.removesuffix(MANAGED)
    return legacy if legacy.is_dir() and not legacy.is_symlink() else None


def bound(home: Path) -> dict[str, Any]:
    """The brain binding of the swarm launch a home was rendered for, empty for a plain home."""
    return profile_chain.rendered_brain(home / "claude")


def seats(root: Path, name: str) -> list[str]:
    """The seats that hold a home of this profile: its plain name, and the name of its swarm seat."""
    plain, managed = _homes(root, name) / CURRENT, _pointer(root, name + MANAGED).is_dir()
    alone = plain.is_dir() and bool(bound(plain))
    return [*([] if alone else [name]), *([name + MANAGED] if managed or alone else [])]


def owner(root: Path, home: Path) -> str | None:
    try:
        parts = home.resolve().relative_to(root.resolve()).parts
    except ValueError:
        return None
    if len(parts) == 2:
        return parts[0]
    return parts[1] if len(parts) == 4 and parts[0] == HOMES else None


def records(root: Path) -> Path:
    """Where the homes of this root are recorded: beside them, so a render into a scratch root writes nothing else."""
    return root / RECORDS


def fresh(root: Path, name: str, stamp: dict[str, Any]) -> Path:
    homes = _homes(root, name)
    homes.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256(json.dumps(stamp, sort_keys=True).encode()).hexdigest()[:12]
    made = Path(tempfile.mkdtemp(prefix=f"{digest}-", dir=homes))
    owned_launches.record_directory("install-folder", made, records(root))
    return made


def _point(pointer: Path, home: Path) -> None:
    staged = pointer.with_name(f".{CURRENT}-{secrets.token_hex(4)}")
    try:
        staged.symlink_to(home.name)
        staged.replace(pointer)
    finally:
        staged.unlink(missing_ok=True)


def promote(root: Path, seat: str, home: Path) -> None:
    """Make a home the newest of its seat. While no plain home stands, the plain link follows the swarm seat, so a
    host that starts only swarm seats builds no plain home."""
    name = seat.removesuffix(MANAGED)
    plain = _homes(root, name) / CURRENT
    follows = seat != name and (not plain.is_dir() or bool(bound(plain)))
    _point(_pointer(root, seat), home)
    if follows:
        _point(plain, home)
    collect(root, name)
    named = root / name
    with suppress(FileExistsError):
        named.symlink_to(Path(HOMES) / name / CURRENT)


def rollouts(root: Path, name: str) -> Path:
    return root / ROLLOUTS / name / "codex"


def adopt_rollouts(root: Path, name: str) -> Path:
    stable = rollouts(root, name)
    homes = _homes(root, name)
    earlier = [p for p in sorted(homes.iterdir()) if not p.is_symlink()] if homes.is_dir() else []
    for home in [*earlier, root / name]:
        for item in CODEX_ROLLOUTS:
            kept = home / "codex" / item
            if kept.is_symlink() or not kept.is_dir():
                continue
            for folder, _, files in os.walk(kept):
                for file in sorted(f for f in files if f.startswith("rollout-") and f.endswith(".jsonl")):
                    path = Path(folder) / file
                    _adopt(path, stable / item / path.relative_to(kept))
    return stable


def _adopt(path: Path, target: Path) -> None:
    """Copy a rollout, since a live home keeps writing its own; the newer copy wins and a vanished one is left out."""
    staged = target.with_name(f".{target.name}.{secrets.token_hex(4)}")
    try:
        try:
            if path.is_symlink() or (target.exists() and target.stat().st_mtime >= path.stat().st_mtime):
                return
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, staged)
        except FileNotFoundError:
            return
        staged.replace(target)
    finally:
        staged.unlink(missing_ok=True)


def has_codex_rollout(root: Path, name: str, conversation_id: str) -> bool:
    if not conversation_id:
        return False
    stable = adopt_rollouts(root, name)
    return any(
        next((stable / item).rglob(f"rollout-*-{glob.escape(conversation_id)}.jsonl"), None) for item in CODEX_ROLLOUTS
    )


def _held(home: Path, live: list[Path]) -> bool:
    """Whether an old home stays: in use, or inside the grace, since a launch reads its home before its harness
    process exists to hold it. A home another render removed does not."""
    try:
        changed = home.stat().st_mtime
    except FileNotFoundError:
        return False
    return time.time() - changed < GRACE_SECONDS or any(path.is_relative_to(home.resolve()) for path in live)


def _pass_over_missing(_function: object, _path: object, error: BaseException) -> None:
    if not isinstance(error, FileNotFoundError):
        raise error


def _remove(home: Path) -> None:
    shutil.rmtree(home, onexc=_pass_over_missing)


def in_use(home: Path, live: list[Path]) -> str:
    """Why a rendered home stays, or an empty text."""
    if any(entry.is_symlink() and entry.resolve() == home.resolve() for entry in home.parent.iterdir()):
        return "the newest home of its profile"
    return "in use or just made" if _held(home, live) else ""


def discard(home: Path) -> None:
    """Remove one rendered home; the conversations written into it are kept first."""
    adopt_rollouts(home.parents[2], home.parent.name)
    _remove(home)


def collect(root: Path, name: str) -> None:
    adopt_rollouts(root, name)
    homes = _homes(root, name)
    kept = {_pointer(root, seat).resolve() for seat in (name, name + MANAGED)}
    old = [p for p in homes.iterdir() if p.is_dir() and not p.is_symlink() and p.resolve() not in kept]
    legacy = root / name
    if legacy.is_dir() and not legacy.is_symlink():
        old.append(legacy)
    live = live_homes()
    for home in old:
        if not _held(home, live):
            _remove(home)


def retire(root: Path, name: str) -> bool:
    """Remove every compiled home of name and its named link unless one is in use or inside the launch grace."""
    homes, named = _homes(root, name), root / name
    found = [p for p in homes.iterdir() if p.is_dir() and not p.is_symlink()] if homes.is_dir() else []
    if named.is_dir() and not named.is_symlink():
        found.append(named)
    if not found and not homes.is_dir() and not named.is_symlink():
        return False
    live = live_homes()
    if any(_held(home, live) for home in found):
        return False
    adopt_rollouts(root, name)
    for home in found:
        _remove(home)
    if homes.is_dir():
        _remove(homes)
    if named.is_symlink():
        named.unlink(missing_ok=True)
    return True
