import json
import os
from pathlib import Path
from typing import cast

from scripts.profiles import binding, compiled, render


def check() -> bool:
    target = os.environ.get("AGENTIHOOKS_TARGET", "claude")
    variable = binding.HOMES.get(target)
    selected = os.environ.get(variable, "") if variable else ""
    if not selected:
        return False
    home = Path(selected).expanduser().resolve()
    try:
        binding.inspect(home, "engineer", target)
        stamp = json.loads((home / render.STAMP).read_text())
        start = (home / binding.PERSONAS[target]).read_text()
    except (OSError, ValueError, AttributeError):
        return False
    return (
        isinstance(stamp, dict) and cast(dict[str, object], stamp).get(compiled.KEY) is True and 0 < len(start) < 16000
    )
