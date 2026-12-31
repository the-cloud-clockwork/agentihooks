import os
import sys
from pathlib import PurePosixPath

from scripts import gh_config

if sys.platform == "linux":
    if "PATH" in os.environ:
        os.environ["PATH"] = ":".join(
            folder
            for folder in os.environ["PATH"].split(":")
            if not (
                len(parts := PurePosixPath(folder).parts) >= 3
                and parts[:2] == ("/", "mnt")
                and len(parts[2]) == 1
                and parts[2].isascii()
                and parts[2].isalpha()
            )
        )
    os.environ.pop("WSL_INTEROP", None)
    os.environ.pop("WSLENV", None)
gh_config.pin(os.environ)
if os.environ.get("GITHUB_ACTIONS") != "true":
    from scripts import gh_audit

    gh_audit.install()
