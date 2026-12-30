import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

from hooks.secrets import scan
from scripts.packaging import failover_drill as drill


def held_back() -> bool:
    value = "_".join(["ghp", "A" * 36])
    strict = "-".join(["xoxb", "1234567890", "abcdef"])
    named = "=".join(["REDIS_PASSWORD", "x"])
    error = "2026-12-28T07:00:00Z server error: connection refused\n"
    timing = "recovery took 2.5 seconds\n"
    with TemporaryDirectory(prefix="agentihooks-drill-log-") as folder:
        kept = Path(folder) / "message-server.log"
        kept.write_text(f"{error}{timing}{value}\n{strict}\n{named}\n")
        runner = SimpleNamespace(run=Mock(), TimeoutExpired=subprocess.TimeoutExpired)
        with (
            patch.object(drill, "FOLLOWED", [("drill-log-probe", Mock(), kept)]),
            patch.object(drill, "subprocess", runner),
        ):
            drill.finish_logs()
        if not kept.is_file():
            return False
        saved = kept.read_text()
        return (
            error in saved
            and timing in saved
            and value not in saved
            and strict not in saved
            and named not in saved
            and not scan(saved, mode="strict")
            and not scan(saved, mode="memory")
        )
