"""Live check that one init which installs three harnesses checks the declared dependencies once, over a made up manifest
and state folder."""

import json
import sys
from argparse import Namespace
from collections.abc import Iterator
from pathlib import Path
from tempfile import TemporaryDirectory
from types import ModuleType
from unittest.mock import patch

HARNESSES = 3


def once() -> bool:
    """Whether the first harness writes one full check and the two others reuse its result."""
    from scripts import deps_preflight, init_reporter

    def install(_args: Namespace, _installer: ModuleType) -> Iterator[None]:
        for harness in range(HARNESSES):
            deps_preflight.ensure(quiet=True, force=True)
            if harness == 0:
                yield

    with TemporaryDirectory() as folder:
        root = Path(folder)
        manifest = root / "deps.json"
        manifest.write_text(json.dumps({"deps": [{"id": "probe", "kind": "system", "check": [sys.executable]}]}))
        installer = ModuleType("installer")
        vars(installer)["AGENTIHOOKS_STATE_DIR"] = root
        with (
            patch.object(deps_preflight, "manifest_paths", return_value=[manifest]),
            patch.object(deps_preflight.mcp_daemon, "state_dir", return_value=root),
            patch.object(deps_preflight.claude_config, "claude_home", return_value=root),
            patch.object(deps_preflight.claude_config, "claude_json", return_value=root / "claude.json"),
            patch.object(deps_preflight.tool_deps, "missing_here", return_value=[]),
            patch.object(deps_preflight, "refresh_codex_wrapper"),
            patch.object(deps_preflight, "satisfied", return_value=True),
            patch.object(init_reporter, "_run_init", install),
        ):
            init_reporter.run_init(Namespace(force=False), installer)
            events = [json.loads(line)["event"] for line in deps_preflight.checks_log().read_text().splitlines()]
    return events == ["start", "dependency", "finish", *["reuse"] * (HARNESSES - 1)]
