import os
import sys
from pathlib import Path

import pytest

CONFIGURED_AT_IMPORT = bool(os.environ.get("CI_RESULTS"))


def directory(config: pytest.Config) -> Path:
    configured = os.environ.get("CI_RESULTS")
    if not configured:
        print(
            f"screenshot CI_RESULTS absent: configured_at_import={CONFIGURED_AT_IMPORT}, "
            f"lab_ports_present={'CI_LAB_PORT_FIRST' in os.environ}, helper={__file__}, cwd={Path.cwd()}",
            file=sys.stderr,
        )
    return Path(configured or "test-results")
