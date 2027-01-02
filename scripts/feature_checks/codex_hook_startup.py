import json
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from scripts.targets import codex_target


def _call(script: Path) -> subprocess.CompletedProcess[str]:
    command = [str(script), "PreToolUse"]
    if os.name == "nt":
        command = ["cmd.exe", "/d", "/c", *command]
    return subprocess.run(
        command,
        input=json.dumps({"hook_event_name": "PreToolUse", "tool_name": "Bash"}),
        capture_output=True,
        text=True,
        timeout=15,
    )


def played(folder: Path) -> bool:
    root = folder / "missing-hook-folder"
    script = folder / codex_target.wrapper_name()
    with patch.object(codex_target, "_install_module", return_value=SimpleNamespace(AGENTIHOOKS_ROOT=root)):
        text = codex_target.wrapper_text({}, sys.executable)
    script.write_text(text)
    script.chmod(0o755)
    refused = _call(script)
    package = root / "hooks"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("")
    (package / "__main__.py").write_text("print('{}')\n")
    repaired = _call(script)
    return (
        refused.returncode == 2
        and not refused.stdout
        and len(refused.stderr.splitlines()) == 1
        and "folder" in refused.stderr
        and "agentihooks init --target codex" in refused.stderr
        and (repaired.returncode, repaired.stdout, repaired.stderr) == (0, "{}\n", "")
    )


def _scratch() -> Path:
    scratch = subprocess.run(["agentihooks", "scratch", "new"], text=True, capture_output=True, timeout=15, check=True)
    return Path(scratch.stdout.strip())


def check() -> bool:
    with TemporaryDirectory(prefix="codex-hook-startup-", dir=_scratch()) as folder:
        return played(Path(folder))
