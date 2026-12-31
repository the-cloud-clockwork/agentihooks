from pathlib import Path

from scripts.platform_compat import file_lock

TEMPLATE = "# Compaction handoff\n"


def _lock(data: Path) -> Path:
    return data.with_name(f"{data.name}.lock")


def unreadable_counts_as_empty(markdown: Path) -> str:
    # ruleid: compaction-handoff-end-removes-unsafely
    try:
        laid = markdown.read_text()
    except OSError:
        laid = TEMPLATE
    return laid


def only_a_missing_file_counts_as_empty(markdown: Path) -> str:
    # ok: compaction-handoff-end-removes-unsafely
    try:
        laid = markdown.read_text()
    except FileNotFoundError:
        laid = TEMPLATE
    except OSError:
        return ""
    return laid


def lock_removed_after_the_lock(data: Path) -> None:
    with file_lock(_lock(data)):
        data.unlink(missing_ok=True)
    # ruleid: compaction-handoff-end-removes-unsafely
    _lock(data).unlink(missing_ok=True)


def lock_removed_inside_the_lock(data: Path) -> None:
    with file_lock(_lock(data)):
        data.unlink(missing_ok=True)
        # ok: compaction-handoff-end-removes-unsafely
        _lock(data).unlink(missing_ok=True)
