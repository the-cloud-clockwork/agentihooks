import shutil
from collections.abc import Callable
from pathlib import Path

from hooks.context.compaction_handoff import JSON_NAME, MARKDOWN_NAME, ORDERS_NAME, STATE, forget, pinned
from hooks.lifecycle.lease import read_lease
from hooks.lifecycle.liveness import Snapshot, holder_alive
from hooks.lifecycle.model import Root
from hooks.lifecycle.scratch import DAY, walk_stats
from scripts.swarm import naming

IDLE_DAYS = 7.0


def _pinned(pin: Path) -> tuple[Path, str] | None:
    lines = [line.strip() for line in pinned(pin)]
    if not lines or not lines[0]:
        return None
    return Path(lines[0]), "".join(lines[1:2])


def _resumes(folder: Path, transcript: str) -> bool:
    return bool(transcript) and Path(transcript).is_file() and (folder / ORDERS_NAME).is_file()


def resumable(home: Path) -> frozenset[str]:
    pins = home / STATE[0]
    found = (_pinned(pin) for pin in (sorted(pins.iterdir()) if pins.is_dir() else []))
    return frozenset(str(held[0]) for held in found if held and _resumes(*held))


def _live(session: str, folder: Path, snap: Snapshot) -> bool:
    if session in snap.sessions.values():
        return True
    leases = (read_lease(unit, "scratch") for unit in (folder, folder.parent))
    return any(
        holder.session_id == session and holder_alive(holder, snap)
        for lease in leases
        if lease
        for holder in lease.holders
    )


def _idle(folder: Path, snap: Snapshot, roots: list[Root]) -> bool:
    days = [root.idle_days for root in roots if root.kind == "scratch" and folder.is_relative_to(root.path)]
    return snap.now - walk_stats(folder)[0] >= (days[0] if days else IDLE_DAYS) * DAY


def _remove(folder: Path, session: str) -> None:
    try:
        own = folder.name == naming.session_folder(session)
    except naming.NamingError:
        own = False
    if own:
        shutil.rmtree(folder)
        return
    for name in (JSON_NAME, MARKDOWN_NAME, ORDERS_NAME, f"{JSON_NAME}.lock"):
        (folder / name).unlink(missing_ok=True)


def sweep_pairs(
    snap: Snapshot,
    home: Path,
    roots: list[Root],
    scope: str = "",
    act: bool = False,
    fresh: Callable[[], Snapshot] | None = None,
) -> list[dict[str, object]]:
    pins = home / STATE[0]
    records: list[dict[str, object]] = []
    again: Snapshot | None = None
    for pin in sorted(pins.iterdir()) if pins.is_dir() else []:
        held = _pinned(pin)
        if held is None or (scope and not held[0].is_relative_to(scope)) or _live(pin.name, held[0], snap):
            continue
        folder = held[0]
        if folder.is_dir() and (_resumes(*held) or not _idle(folder, snap, roots)):
            continue
        inside = any(root.kind == "scratch" and folder.is_relative_to(root.path) for root in roots)
        info: dict[str, object] = {"session": pin.name, "path": str(folder), "action": "would remove"}
        if act:
            again = again or (fresh() if fresh else snap)
            if _live(pin.name, folder, again):
                continue
            try:
                if folder.is_dir() and inside:
                    _remove(folder, pin.name)
                forget(pin.name, home)
                info["action"] = "removed" if inside or not folder.is_dir() else "unpinned"
            except OSError as error:
                info = {"session": pin.name, "path": str(folder), "action": "error", "error": str(error)}
        records.append(info)
    return records
