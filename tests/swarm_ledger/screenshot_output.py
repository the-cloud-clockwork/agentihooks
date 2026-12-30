import os
from pathlib import Path


def directory() -> Path:
    return Path(os.environ.get("CI_RESULTS") or "test-results")
