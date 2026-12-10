import os
import sys
from pathlib import Path
from typing import Any

import pytest
from _pytest.faulthandler import fault_handler_stderr_fd_key


def unsafe(config: Any) -> None:
    # ruleid: feature-pytest-native-timeout-regular-file
    os.dup2(sys.stderr.fileno(), config.stash[fault_handler_stderr_fd_key])


def safe(config: Any, path: Path) -> None:
    with path.open("w") as dump:
        # ok: feature-pytest-native-timeout-regular-file
        os.dup2(dump.fileno(), config.stash[fault_handler_stderr_fd_key])


def unsafe_wrapper() -> None:
    # ruleid: feature-pytest-native-timeout-regular-file
    def pytest_configure(config: Any) -> None:
        from scripts import ci_leg_evidence

        config.pluginmanager.register(ci_leg_evidence, "ci-leg-evidence")


def safe_wrapper() -> None:
    # ok: feature-pytest-native-timeout-regular-file
    @pytest.hookimpl(trylast=True)
    def pytest_configure(config: Any) -> None:
        from scripts import ci_leg_evidence

        config.pluginmanager.register(ci_leg_evidence, "ci-leg-evidence")
