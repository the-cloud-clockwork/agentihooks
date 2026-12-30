import os
from pathlib import Path

import pytest

from tests.pass_record import SOURCE


def directory(config: pytest.Config) -> Path:
    configured = config.stash.get(SOURCE, "") or os.environ.get("CI_RESULTS")
    return Path(configured or "test-results")
