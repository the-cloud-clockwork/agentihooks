"""Live check of how long an enforcement lasts, played in the store of a repository made for it: seven days without a
setting, 90 days at most when one is set, a refusal above that which names both ways, and never to expire as a
setting of its own that still stands ten years later."""

import json
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, cast

DAY_MS = 86_400_000
TEN_YEARS_MS = 3660 * DAY_MS


def _entry(folder: Path, enforcement_id: str) -> dict[str, Any]:
    rows = json.loads((folder / ".agentihooks" / "enforcements.json").read_text())["enforcements"]
    return next(cast(dict[str, Any], row) for row in rows if row["id"] == enforcement_id)


def _lasts(entry: dict[str, Any]) -> int:
    from scripts import ttl

    return (ttl.to_ms(entry["ends_at"]) or 0) - (ttl.to_ms(entry["created_at"]) or 0)


def _refused(call: Any) -> str:
    from hooks.context.enforcement import EnforcementError

    try:
        call()
    except EnforcementError as refusal:
        return str(refusal)
    return ""


def played(folder: Path) -> dict[str, Any]:
    """What each setting gave one enforcement in the repository *folder*."""
    from hooks.context import enforcement
    from scripts import ttl

    subprocess.run(["git", "init", "-q", str(folder)], check=True, timeout=30)
    plain = enforcement.add_enforcement("plain", 1, local=True, cwd=folder) or ""
    kept = enforcement.add_enforcement("kept", 1, local=True, cwd=folder) or ""
    default_days = _lasts(_entry(folder, plain)) // DAY_MS
    enforcement.set_ttl(kept, 90 * DAY_MS, operator=True, local=True, cwd=folder)
    longest_days = _lasts(_entry(folder, kept)) // DAY_MS
    above = _refused(lambda: enforcement.set_ttl(kept, 91 * DAY_MS, operator=True, local=True, cwd=folder))
    agent = _refused(lambda: enforcement.set_never(kept, operator=False, local=True, cwd=folder))
    enforcement.set_never(kept, operator=True, local=True, cwd=folder)
    standing = _entry(folder, kept)
    later = (ttl.to_ms(standing["created_at"]) or 0) + TEN_YEARS_MS
    return {
        "default_days": default_days,
        "longest_days": longest_days,
        "above_ninety_days": above,
        "never_by_an_agent": agent,
        "never_shows_no_end": standing.get(ttl.NEVER) is True and "ends_at" not in standing,
        "never_stands_ten_years_later": not ttl.expired(standing, later),
        "plain_ended_ten_years_later": ttl.expired(_entry(folder, plain), later),
    }


def holds() -> bool:
    """Whether every setting gives an enforcement the time the operator ordered."""
    with TemporaryDirectory() as folder:
        found = played(Path(folder))
    return (
        found["default_days"] == 7
        and found["longest_days"] == 90
        and "90 days" in found["above_ninety_days"]
        and "never" in found["above_ninety_days"]
        and bool(found["never_by_an_agent"])
        and found["never_shows_no_end"]
        and found["never_stands_ten_years_later"]
        and found["plain_ended_ten_years_later"]
    )


def main() -> int:
    with TemporaryDirectory() as folder:
        found = played(Path(folder))
    ok = holds()
    print(json.dumps({**found, "holds": ok}, indent=2))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
