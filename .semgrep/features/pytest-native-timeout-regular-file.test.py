import os
import sys
from pathlib import Path
from typing import Any

from _pytest.faulthandler import fault_handler_stderr_fd_key


def unsafe(config: Any) -> None:
    # ruleid: feature-pytest-native-timeout-regular-file
    os.dup2(sys.stderr.fileno(), config.stash[fault_handler_stderr_fd_key])


def safe(config: Any, path: Path) -> None:
    with path.open("w") as dump:
        # ok: feature-pytest-native-timeout-regular-file
        os.dup2(dump.fileno(), config.stash[fault_handler_stderr_fd_key])
