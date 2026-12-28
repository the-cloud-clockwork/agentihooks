"""The fresh session check of the kept price fails once the planner loses it."""

import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from scripts.ci_mutation import kept, plan
from scripts.feature_checks import mutation_kept_price
from scripts.swarm import fresh_proof
from tests.swarm.hold_discovery import tracked

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.feature("mutation-gate-prices-from-kept-results")
def test_the_live_check_is_registered_and_passes() -> None:
    assert fresh_proof.CHECKS["mutation-price-from-kept-rows"] is mutation_kept_price.priced
    assert mutation_kept_price.priced()


@pytest.mark.feature("mutation-gate-prices-from-kept-results")
def test_the_live_check_passes_in_a_session_without_the_test_packages() -> None:
    script = (
        "import importlib.util, sys\n"
        "importlib.util.find_spec = lambda name: None\n"
        "sys.modules.update(dict.fromkeys(('libcst', 'coverage')))\n"
        "from scripts.feature_checks import mutation_kept_price\n"
        "print(mutation_kept_price.priced(), 'pytest' in sys.modules)\n"
    )
    plain = tracked(ROOT / "scripts", ROOT).parent
    done = subprocess.run([sys.executable, "-c", script], cwd=plain, capture_output=True, text=True, timeout=60)
    assert done.stdout == "True False\n", done.stderr


def no_price(rows: list[kept.Row]) -> float | None:
    return None


def without_the_floor(rows: list[kept.Row]) -> float | None:
    return 5.6 + 1.25 * rows[0]["seconds"] if rows and "seconds" in rows[0] else None


def without_paths(store: dict[str, Any], data: bytes, earlier: dict[str, Any] | None = None) -> None:
    return None


@pytest.mark.feature("mutation-gate-prices-from-kept-results")
@pytest.mark.parametrize(
    ("module", "name", "fault"),
    [(plan, "kept_price", no_price), (plan, "kept_price", without_the_floor), (kept, "merge_record", without_paths)],
    ids=["never-priced", "under-the-earlier-charge", "rows-not-handed-back"],
)
def test_the_live_check_fails_once_the_kept_price_is_gone(
    monkeypatch: pytest.MonkeyPatch, module: Any, name: str, fault: Any
) -> None:
    monkeypatch.setattr(module, name, fault)
    assert not mutation_kept_price.priced()
