"""The Swarm tab holds no Recovery, Freezes or Architecture panel, and no served page file names one."""

import re

import pytest

from scripts.swarm_ledger import ledger_core as core
from tests.swarm_ledger.ledger_page import page_source

pytestmark = pytest.mark.unit

PANELS = {
    "Recovery": ("recovery-box", "recovery-fold", "recovery-count", "recovery-table", "swarm-recovery"),
    "Freezes": ("freeze-box", "freeze-fold", "freeze-count", "freeze-table", "swarm-freezes"),
    "Architecture": (
        "architecture-box",
        "architecture-fold",
        "architecture-count",
        "architecture-status",
        "architecture-table",
        "swarm-architecture",
    ),
}
ELEMENTS = sorted(name for names in PANELS.values() for name in names)
KEPT = ["Quota", "Hives", "Overlays", "Agents", "Handoff outcomes", "Brain context"]


def swarm_box() -> str:
    return page_source().split('<div id="swarm-box">', 1)[1].split('<aside id="stats-column"', 1)[0]


@pytest.mark.parametrize("panel", sorted(PANELS))
def test_the_swarm_tab_renders_no_removed_panel(panel: str) -> None:
    box = swarm_box()
    assert f"<h3>{panel}</h3>" not in box
    for name in PANELS[panel]:
        assert f'id="{name}"' not in box
        assert f'data-row="{name}"' not in box


def test_the_swarm_tab_keeps_its_six_panels_in_order() -> None:
    assert re.findall(r"<h3>([^<]+)</h3>", swarm_box()) == KEPT


@pytest.mark.parametrize("name", ELEMENTS)
def test_no_served_page_file_names_a_removed_panel_element(name: str) -> None:
    naming = [asset for asset, path in core.static_assets().items() if name in path.read_text(encoding="utf-8")]
    assert naming == []
    assert name not in page_source()


def test_the_page_serves_no_architecture_script() -> None:
    assert "js/architecture.js" not in core.static_assets()


CALLS = [
    "loadArchitecture",
    "readArchitecture",
    "writeArchitecture",
    "renderRecovery",
    "recoveryCards",
    "renderFreezes",
]


@pytest.mark.parametrize("call", CALLS)
def test_the_page_calls_no_function_of_a_removed_panel(call: str) -> None:
    assert call not in page_source()
