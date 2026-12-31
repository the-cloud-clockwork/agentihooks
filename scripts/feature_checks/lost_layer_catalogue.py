"""Live check that a profile home whose bundle cannot be found keeps the documents it was rendered with, played by the
installed code over a made up home."""

import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

DOC = "rule/probe"


def kept() -> bool:
    """Whether the home still lists its one rendered document."""
    from hooks.context import profile_chain
    from hooks.mcp._library import LIBRARY
    from scripts.profiles import doctrine

    row = {"id": DOC, "group": DOC, "description": "", "place": "demand", "file": f"{doctrine.DIR}/docs/000.md"}
    stamp = {"chain": ["package:engineer"], "profiles": "source", "bundle_commit": "rendered"}
    named = ("AGENTIHOOKS_BUNDLE_PATH", profile_chain.SHARED_BUNDLE_ENV, profile_chain.USER_BUNDLE_ENV)
    environ = {name: value for name, value in os.environ.items() if name not in named}
    with (
        TemporaryDirectory() as folder,
        patch.dict(os.environ, environ, clear=True),
        patch.object(profile_chain, "read_state", return_value={}),
    ):
        home = Path(folder).resolve()
        (home / doctrine.DIR / "docs").mkdir(parents=True)
        (home / row["file"]).write_text("Kept.\n")
        (home / doctrine.DIR / doctrine.INDEX).write_text(json.dumps({"docs": [row]}))
        (home / profile_chain.RENDER_STAMP).write_text(json.dumps({"render": stamp}))
        found = LIBRARY.home(home)
        return found is not None and list(found.documents) == [DOC]
