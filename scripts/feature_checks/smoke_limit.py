"""Live check that the smoke job of the gate may run longer than its slowest measured checkout and the slowest measured
rest of the job together, read from the workflow of this checkout."""

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
SLOWEST_CHECKOUT_SECONDS = 323
SLOWEST_REST_SECONDS = 165


def held(root: Path = ROOT) -> bool:
    """Whether the limit of the smoke job in the workflow at the root holds one slow download and the work after it."""
    workflow = yaml.safe_load((root / ".github/workflows/brain-smoke.yml").read_text())
    limit = int(workflow["jobs"]["smoke"]["timeout-minutes"]) * 60
    return limit > SLOWEST_CHECKOUT_SECONDS + SLOWEST_REST_SECONDS
