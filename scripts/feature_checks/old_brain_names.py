"""Live check that the end of a turn keeps its markers without reading a brain setting under its old name, and that a
value set under an old name still counts and is told once. It runs in a folder of its own and nothing is sent."""

import json
import os
from collections.abc import Callable, Mapping
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock, patch

from scripts.swarm import brain_binding, naming

WORDS = "<!-- @lesson -->the lesson of a made up turn<!-- @/lesson -->"
LEFT_OUT = (brain_binding.VARIABLE, "KUBERNETES_SERVICE_HOST")


def told_once() -> bool:
    with TemporaryDirectory() as folder:
        root = Path(folder)
        new, old = root / "new", root / "old"
        plain = _deprecations(root, new, {})
        kept = len(_markers(new)) == 1
        named = _deprecations(root, new, {"BRAIN_WRITER_OUTBOX": str(old)})
        return kept and (plain, named) == (0, 1) and (len(_markers(new)), len(_markers(old))) == (1, 1)


def _markers(outbox: Path) -> list[Path]:
    return list(outbox.rglob("*.json"))


def _deprecations(root: Path, outbox: Path, old: Mapping[str, str]) -> int:
    """How often one turn that ended told that the old names are deprecated, with these values set under them."""
    from hooks import _async, common, config
    from hooks.connectors import discovery, lifecycle
    from hooks.context import doctrine_triggers, project_identity, project_sessions

    def at_once(job: Callable[..., Any], *args: Any, timeout_sec: int, task_name: str) -> None:
        job(*args)

    (root / "doctrine").mkdir(exist_ok=True)
    (root / "doctrine" / "index.json").write_text(json.dumps({"docs": [], "connectors": {"brain": {}}}))
    speaker = SimpleNamespace(settings=lambda: {"BRAIN_WRITER_ENABLED": True, "BRAIN_WRITER_OUTBOX": str(outbox)})
    log = Mock()
    with ExitStack() as stack:
        stack.enter_context(patch.dict(os.environ, {"AGENTIHOOKS_CONNECTORS": ""}))
        for name in LEFT_OUT:
            os.environ.pop(name, None)
        replaced: tuple[tuple[object, str, object], ...] = (
            (common, "log", log),
            (config, "AGENTIHOOKS_HOME", root),
            (discovery, "installed", Mock(return_value={"agentibrain": speaker})),
            (discovery, "load", Mock(return_value=speaker)),
            (doctrine_triggers, "session_home", Mock(return_value=root)),
            (_async, "fork_and_call", at_once),
            (project_sessions, "marker_scope", Mock(return_value=None)),
            (project_sessions, "lookup", Mock(return_value=None)),
            (project_identity, "resolve_project", Mock(return_value=None)),
            *((config, name, value) for name, value in old.items()),
            (config, "_BRAIN_COMPAT_WARNED", False),
        )
        for target, name, value in replaced:
            stack.enter_context(patch.object(target, name, value))
        log.reset_mock()
        lifecycle.stop(naming.build("engineer", "a1b2c3", 1), str(root), "", WORDS)
    return sum("deprecated" in str(call.args[0]) for call in log.call_args_list)
