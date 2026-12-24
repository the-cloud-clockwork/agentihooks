"""A fix carries one regression test and its feature map entry, and no text limits the areas of a planned task."""

import re
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]
MANIFESTO = ROOT / "profiles" / "package" / "manifestos" / "DEVELOPMENT-MANIFESTO.md"
RULE = "Every fix carries one regression test and its feature map entry, and nothing more is asked of it before `dev`"
FOUR_PROTECTIONS = re.compile(
    r"regression test, (?:a |its )?feature map entry, (?:a )?Semgrep rule|carries its own protections|\bfour protections\b",
    re.IGNORECASE,
)
AREA_LIMIT = re.compile(
    r"AGENTIHOOKS_PLAN_MAX_AREAS|max_areas|(?:at most|more than|over|above) (?:six|6) (?:territory )?areas"
    r"|(?:six|6) territory areas",
    re.IGNORECASE,
)


def _hits(pattern: re.Pattern[str], folders: tuple[str, ...]) -> list[str]:
    paths = [p for name in folders for p in (ROOT / name).rglob("*") if p.suffix in {".md", ".py", ".json"}]
    assert paths
    return [
        f"{path.relative_to(ROOT)}: {found.group(0)}"
        for path in sorted(paths)
        for found in pattern.finditer(" ".join(path.read_text(errors="ignore").split()))
    ]


@pytest.mark.feature("one-regression-test-per-fix")
def test_a_fix_is_asked_one_regression_test_and_its_feature_map_entry() -> None:
    assert RULE in " ".join(MANIFESTO.read_text().split())
    assert _hits(FOUR_PROTECTIONS, ("profiles", "scripts", "hooks")) == []


@pytest.mark.feature("plan-check-no-area-limit")
def test_no_text_limits_the_areas_of_a_planned_task() -> None:
    assert _hits(AREA_LIMIT, ("docs", "profiles", "scripts", "hooks")) == []
