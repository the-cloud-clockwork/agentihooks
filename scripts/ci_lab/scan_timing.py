import json
import logging
import os
import shlex
import shutil
from pathlib import Path
from typing import cast

BASELINE = "semgrep/scan/fail-on-findings-new-against-the-base"
LOG = logging.getLogger(__name__)
SCRIPT = r"""#!/usr/bin/env bash
set -euo pipefail
if [[ "${1:-}" != scan ]]; then exec __SCANNER__ "$@"; fi
report=""
for arg in "$@"; do
  case "$arg" in --json-output=*) report="${arg#--json-output=}" ;; esac
done
before=""
if [[ -f "$report" ]]; then before="$(stat -c '%i %y %z %s' "$report")"; fi
code=0
LC_NUMERIC=C
TIMEFORMAT='{"real_seconds":%R,"user_seconds":%U,"system_seconds":%S}'
{ time __SCANNER__ "$@" --time 2>&3; } 3>&2 2> "$RUNNER_TEMP/scan-time.$$.json" || code=$?
if [[ -f "$report" && "$before" != "$(stat -c '%i %y %z %s' "$report")" ]]; then
  jq '.time.profiling_times // null' "$report" > "$RUNNER_TEMP/scan-profile.$$.json" ||
    echo "Could not retain the scanner time profile" >&2
else
  echo null > "$RUNNER_TEMP/scan-profile.$$.json"
fi
exit "$code"
"""


def instrument(root: Path, path: str) -> str:
    scanner = shutil.which("semgrep", path=path)
    if scanner is None:
        return path
    tools = root / "scan-tools"
    tools.mkdir(exist_ok=True)
    wrapper = tools / "semgrep"
    wrapper.write_text(SCRIPT.replace("__SCANNER__", shlex.quote(scanner)))
    wrapper.chmod(0o755)
    return f"{tools}{os.pathsep}{path}"


def _records(root: Path, pattern: str) -> dict[str, dict[str, float]]:
    records: dict[str, dict[str, float]] = {}
    for path in sorted(root.glob(pattern)):
        try:
            value: object = json.loads(path.read_text())
        except (OSError, ValueError) as exc:
            LOG.warning("Could not read scan timing %s: %s", path, exc)
            continue
        if isinstance(value, dict):
            record = cast("dict[str, object]", value)
            records[path.name.partition(".")[2]] = {
                key: float(item)
                for key, item in record.items()
                if isinstance(item, (int, float)) and not isinstance(item, bool)
            }
    return records


def _sum(records: dict[str, dict[str, float]], key: str) -> float | None:
    rows = records.values()
    return sum(record[key] for record in rows) if records and all(key in record for record in rows) else None


def report(root: Path, preparation_seconds: float, slots: int) -> dict[str, float | int | None]:
    profiles = {
        key: row
        for key, row in _records(root, "scan-profile.*.json").items()
        if "config_time" in row and "core_time" in row
    }
    commands = _records(root, "scan-time.*.json")
    count = len(tuple(root.glob("scan-time.*.json")))
    complete = profiles.keys() == commands.keys() and len(commands) == count
    user, system = _sum(commands, "user_seconds"), _sum(commands, "system_seconds")
    return {
        "preparation_seconds": preparation_seconds,
        "rule_loading_seconds": _sum(profiles, "config_time") if complete else None,
        "scan_seconds": _sum(profiles, "core_time") if complete else None,
        "command_seconds": _sum(commands, "real_seconds") if len(commands) == count else None,
        "cpu_seconds": user + system if user is not None and system is not None and len(commands) == count else None,
        "profiled_scans": len(profiles),
        "commands": count,
        "slots": slots,
    }
