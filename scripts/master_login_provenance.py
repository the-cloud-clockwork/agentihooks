import fcntl
import json
import os
import tempfile
import time
from pathlib import Path
from typing import Any, Literal, cast

FILENAME = "provenance.json"
NUMBERS = (
    "login_completed_at",
    "login_epoch",
    "publication_at",
    "publication_epoch",
    "publication_generation",
    "recovery_at",
    "recovery_store_at",
    "recovery_epoch",
    "recovery_generation",
    "access_expires_at",
)
Publication = Literal[
    "unknown",
    "pending",
    "disabled",
    "store_refused",
    "published",
    "superseded",
    "missing_refresh",
    "failed",
    "unconfigured",
]
Recovery = Literal["unknown", "missing", "identical", "local_newer", "restored", "failed"]
RESULTS = {
    "publication_result": (
        "unknown",
        "pending",
        "disabled",
        "store_refused",
        "published",
        "superseded",
        "missing_refresh",
        "failed",
        "unconfigured",
    ),
    "recovery_result": ("unknown", "missing", "identical", "local_newer", "restored", "failed"),
    "recovery_store_result": ("unknown", "unconfigured", "loaded", "failed"),
}


def _empty() -> dict[str, Any]:
    return {
        **dict.fromkeys(NUMBERS),
        **dict.fromkeys(RESULTS, "unknown"),
        "recovery_forced": None,
        "removed_epoch": None,
    }


def _load(folder: Path) -> dict[str, Any]:
    record = _empty()
    try:
        with os.fdopen(os.open(folder / FILENAME, os.O_RDONLY | os.O_NOFOLLOW)) as stream:
            doc = json.load(stream)
    except (OSError, ValueError):
        return record
    if not isinstance(doc, dict):
        return record
    doc = cast(dict[str, Any], doc)
    for key in (*NUMBERS, "removed_epoch"):
        value = doc.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool) and 0 <= value <= 2**53:
            record[key] = value
    for key, allowed in RESULTS.items():
        if doc.get(key) in allowed:
            record[key] = doc[key]
    if type(doc.get("recovery_forced")) is bool:
        record["recovery_forced"] = doc["recovery_forced"]
    return record


def read(folder: Path, now: float | None = None) -> dict[str, Any]:
    record = _load(folder)
    record.pop("removed_epoch")
    expires = record["access_expires_at"]
    record["expiry_class"] = "unknown"
    if expires:
        record["expiry_class"] = (
            "cached_access_expired"
            if expires <= (time.time() if now is None else now) * 1000
            else "cached_access_valid"
        )
    record["refresh_expiry_class"] = "unknown"
    return record


def _write(folder: Path, record: dict[str, Any]) -> None:
    with tempfile.NamedTemporaryFile(mode="w", dir=folder, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            json.dump(record, stream)
            stream.flush()
            os.fsync(stream.fileno())
            temporary.replace(folder / FILENAME)
        finally:
            temporary.unlink(missing_ok=True)


def _update(folder: Path, changes: dict[str, Any], reset: bool = False, epoch: int | None = None) -> None:
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (folder / "provenance.lock").open("a+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        record = _load(folder)
        if epoch is not None and (
            (record["login_epoch"] or 0) > epoch
            or (record["removed_epoch"] is not None and epoch <= record["removed_epoch"])
        ):
            return
        _write(folder, {**(_empty() if reset else record), **changes})


def completed(folder: Path, epoch: int) -> None:
    _update(
        folder,
        {"login_completed_at": time.time(), "login_epoch": epoch, "publication_result": "pending"},
        reset=True,
        epoch=epoch,
    )


def publication(folder: Path, result: Publication, epoch: int, generation: int = 0) -> None:
    _update(
        folder,
        {
            "publication_result": result,
            "publication_at": time.time(),
            "publication_epoch": epoch,
            "publication_generation": generation or None,
            **({"access_expires_at": generation} if generation else {}),
        },
        epoch=epoch,
    )


def recovery(
    folder: Path, result: Recovery, epoch: int = 0, generation: int = 0, expires: int = 0, forced: bool = False
) -> None:
    _update(
        folder,
        {
            "recovery_result": result,
            "recovery_at": time.time(),
            "recovery_epoch": epoch or None,
            "recovery_generation": generation or None,
            "recovery_forced": forced,
            "access_expires_at": expires or None,
        },
    )


def recovery_store(folder: Path, result: Literal["unconfigured", "loaded", "failed"]) -> None:
    _update(folder, {"recovery_store_result": result, "recovery_store_at": time.time()})


def clear(folder: Path, epoch: int = 0) -> None:
    with (folder / "provenance.lock").open("a+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        record = _load(folder)
        barrier = max(epoch, record["removed_epoch"] or 0, record["login_epoch"] or 0)
        _write(folder, {**_empty(), "removed_epoch": barrier})
