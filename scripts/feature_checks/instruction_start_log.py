import json
import re
from collections.abc import Callable
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, cast
from unittest.mock import patch
from uuid import uuid4

SETTINGS = Path(__file__).resolve().parents[2] / "profiles/_base/settings.base.json"


def startup() -> bool:
    from hooks import config, hook_manager
    from hooks.context import instructions_loaded
    from scripts.select_profile import dispatch

    settings = json.loads(SETTINGS.read_text(encoding="utf-8"))
    groups = settings["hooks"].get("InstructionsLoaded", [])
    if not any(re.fullmatch(group.get("matcher", ".*"), "session_start") for group in groups):
        return False
    session = str(uuid4())
    handler = cast(Callable[[dict[str, Any]], None], getattr(hook_manager, "EVENT_HANDLERS")["InstructionsLoaded"])
    with TemporaryDirectory() as folder, patch.object(config, "AGENTIHOOKS_HOME", Path(folder) / "state"):
        files = [(Path(folder) / "first.md", "é猫", 2), (Path(folder) / "second.md", "abc", 3)]
        for path, text, _ in files:
            path.write_text(text, encoding="utf-8")
            handler(
                {
                    "hook_event_name": "InstructionsLoaded",
                    "session_id": session,
                    "file_path": str(path),
                    "load_reason": "session_start",
                    "memory_type": "Project",
                }
            )
        log = instructions_loaded.log_path()
        if not log.is_file():
            return False
        rows = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
        found = [(row["reason"], row["path"], row["chars"]) for row in rows if row["session"] == session]
        if found != [("session_start", str(path), chars) for path, _, chars in files]:
            return False
        output = StringIO()
        with redirect_stdout(output), redirect_stderr(StringIO()):
            try:
                result = dispatch(["profile", "loaded", session])
            except SystemExit:
                return False
        return result == 0 and output.getvalue() == "Reason\tFiles\tChars\nsession_start\t2\t5\n"
