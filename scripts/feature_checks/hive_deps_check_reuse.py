import json
import sys
from math import isclose
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, cast
from unittest.mock import patch

from scripts import deps_preflight
from scripts.hive import config


def holds() -> bool:
    with TemporaryDirectory() as folder:
        root = Path(folder)
        manifest = root / "deps.json"
        manifest.write_text(
            json.dumps(
                {"deps": [{"id": name, "kind": "system", "check": [sys.executable]} for name in ("healthy", "failing")]}
            )
        )
        now = [100_000.0]
        calls: list[str] = []

        def satisfied(dep: deps_preflight.Dep) -> bool:
            calls.append(dep.id)
            return dep.id == "healthy"

        with (
            patch.object(deps_preflight, "manifest_paths", return_value=[manifest]),
            patch.object(deps_preflight.mcp_daemon, "state_dir", return_value=root),
            patch.object(deps_preflight, "satisfied", side_effect=satisfied),
            patch.object(deps_preflight.time, "time", side_effect=lambda: now[0]),
        ):
            for minute in range(60):
                now[0] = 100_000.0 + minute * 60
                if cast(Any, config)._deps() != ["healthy"]:
                    return False
            stamp = json.loads((root / "deps.stamp").read_text())
            return calls == ["healthy", "failing", "failing"] and isclose(stamp["ok_at"], 100_000.0)
