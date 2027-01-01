"""Live check that the installed canary runner ends the child and the grandchild a played session leaves. The session is
a stand in: no profile is rendered, no server starts and no model is asked."""

import json
import os
import shlex
from contextlib import nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

HELPER_S = 60


def _stand_ins(folder: Path, launched: str, pids: Path) -> None:
    helper = f'sleep {HELPER_S} & echo "$$ $!" > "$0"; wait'
    session = (
        f"setsid bash -c {shlex.quote(helper)} {shlex.quote(str(pids))} > /dev/null 2>&1 &\n"
        f"for _ in {{1..300}}; do [[ -s {shlex.quote(str(pids))} ]] && break; sleep 0.1; done\n"
    )
    folder.mkdir()
    for name, text in {"agentihooks": f'shift\nexec "${launched}" "$@"\n', "claude": session}.items():
        (folder / name).write_text(f"#!/usr/bin/env bash\n{text}")
        (folder / name).chmod(0o755)


def holds() -> bool:
    """Whether both helpers started and neither runs once the play has ended."""
    from hooks import proc
    from scripts.doctrine import canary
    from scripts.doctrine.canary_case import Case
    from scripts.profiles import certify, measure
    from scripts.routing import launch_override

    def rendered(_profile: str, agent: str, state: Path, _environ: dict[str, str]) -> Path:
        home = state / "probe" / agent
        home.mkdir(parents=True)
        servers = {"agentihooks": {"url": "http://localhost/mcp"}}
        (home / ".claude.json").write_text(json.dumps({"mcpServers": servers}))
        return home

    with TemporaryDirectory() as name:
        folder = Path(name)
        pids = folder / "pids"
        _stand_ins(folder / "path", launch_override.ENV["claude"], pids)
        with (
            patch.dict(os.environ, {"PATH": f"{folder / 'path'}{os.pathsep}{os.environ['PATH']}"}),
            patch.object(measure, "render_scratch", rendered),
            patch.object(certify, "serving", Mock(return_value=nullcontext((1, 0)))),
        ):
            canary.run(canary.Cell("probe", "claude", "off"), Case("probe", "probe", (), ()), folder / "play")
        helpers = [proc.find(int(pid)) for pid in pids.read_text().split()] if pids.exists() else []
    return len(helpers) == 2 and all(helper is None or helper.state == proc.ZOMBIE for helper in helpers)
