import json
import logging
import os
import shlex
import shutil
from pathlib import Path

BASELINE = "semgrep/scan/fail-on-findings-new-against-the-base"
LOG = logging.getLogger(__name__)
SCRIPT = r"""#!/usr/bin/env bash
set -euo pipefail
if [[ "${1:-}" != scan ]]; then exec __SCANNER__ "$@"; fi
report=""
for arg in "$@"; do
  case "$arg" in --json-output=*) report="${arg#--json-output=}" ;; esac
done
code=0
LC_NUMERIC=C
TIMEFORMAT='{"real_seconds":%R,"user_seconds":%U,"system_seconds":%S}'
{ time __SCANNER__ "$@" --time 2>&3; } 3>&2 2> "$RUNNER_TEMP/scan-time.$$.json" || code=$?
if [[ -f "$report" ]]; then
  jq '.time.profiling_times // null' "$report" > "$RUNNER_TEMP/scan-profile.$$.json" ||
    echo "Could not retain the scanner time profile" >&2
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


def _records(root: Path, pattern: str) -> list[dict[str, float]]:
    records = []
    for path in sorted(root.glob(pattern)):
        try:
            value = json.loads(path.read_text())
        except (OSError, ValueError) as exc:
            LOG.warning("Could not read scan timing %s: %s", path, exc)
            continue
        if isinstance(value, dict):
            records.append({key: float(item) for key, item in value.items() if type(item) in (int, float)})
    return records


def _sum(records: list[dict[str, float]], key: str) -> float | None:
    return sum(record[key] for record in records) if records and all(key in record for record in records) else None


def report(root: Path, preparation_seconds: float, slots: int) -> dict[str, float | int | None]:
    profiles = _records(root, "scan-profile.*.json")
    commands = _records(root, "scan-time.*.json")
    user, system = _sum(commands, "user_seconds"), _sum(commands, "system_seconds")
    return {
        "preparation_seconds": preparation_seconds,
        "rule_loading_seconds": _sum(profiles, "config_time"),
        "scan_seconds": _sum(profiles, "core_time"),
        "command_seconds": _sum(commands, "real_seconds"),
        "cpu_seconds": user + system if user is not None and system is not None else None,
        "profiled_scans": len(profiles),
        "commands": len(commands),
        "slots": slots,
    }
