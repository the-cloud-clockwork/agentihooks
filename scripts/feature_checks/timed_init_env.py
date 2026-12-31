"""Live check that the installed timed update starts its init with no session variable, even where an env file of the
machine sets one. The init it starts is a stand in that only reads its own environment."""

import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

SOURCE = Path(__file__).resolve().parents[2]
STAND_IN = """import os
import sys

import hooks.config

if not os.environ.get("AGENTIHOOKS_TIMED_INIT_PROBE"):
    sys.exit(2)
sys.exit(any(os.environ.get(name) for name in ("AGENTIHOOKS_SWARM", "AGENTIHOOKS_PROFILE")))
"""


def unset() -> bool:
    from hooks.lifecycle import reinstall

    names = (*reinstall.BLANKED_ENV, "AGENTIHOOKS_TIMED_INIT_PROBE")
    with TemporaryDirectory() as folder:
        home, root = Path(folder, "home"), Path(folder, "root")
        home.mkdir()
        (home / "hive.env").write_text("".join(f"{name}=probe\n" for name in names))
        (root / "scripts").mkdir(parents=True)
        (root / "scripts" / "__init__.py").write_text(
            f"__path__.append({str(SOURCE / 'scripts')!r})\n" + (SOURCE / "scripts" / "__init__.py").read_text()
        )
        (root / "scripts" / "install.py").write_text(STAND_IN)
        with mock.patch.dict(os.environ, {"AGENTIHOOKS_HOME": str(home), "PYTHONPATH": str(SOURCE)}):
            return reinstall.run_init(sys.executable, root)
