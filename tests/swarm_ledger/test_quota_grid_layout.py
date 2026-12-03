"""Swarm tab quota table at laptop widths: fixed grid from the design record's desktop width, clipped cells end in an ellipsis with their text on hover."""

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from tests.swarm_ledger import test_quota_routing_panel as routing

browser = routing.browser
routing_page = routing.routing_page

ROOT = Path(__file__).resolve().parents[2]
TABLET = next(
    int(point["value"].removesuffix("px"))
    for point in json.loads((ROOT / ".impeccable/design.json").read_text())["extensions"]["breakpoints"]
    if point["name"] == "tablet"
)
CELLS = """
() => [...document.querySelectorAll('#quota-table th, #quota-table td')].map((cell) => {
  const style = getComputedStyle(cell);
  const ink = document.createRange();
  ink.selectNodeContents(cell);
  return {
    text: cell.textContent.replace(/\\s+/g, ' ').trim(),
    tip: (window.ledgerTip(cell) || '').replace(/\\s+/g, ' ').trim(),
    clipped: cell.scrollWidth > cell.clientWidth,
    paintsOut: style.overflowX === 'visible' && ink.getBoundingClientRect().right > cell.getBoundingClientRect().right + 0.5,
    ellipsis: style.overflowX === 'hidden' && style.textOverflow === 'ellipsis' && style.whiteSpace === 'nowrap',
    control: Boolean(cell.querySelector('input, select, textarea')),
  };
})
"""


@pytest.mark.feature("swarm-quota-grid-layout")
@pytest.mark.parametrize("width", [1024, 1366])
def test_quota_cells_that_do_not_fit_end_in_an_ellipsis_with_their_text_on_hover(
    routing_page: Callable[..., Any], width: int
) -> None:
    page = routing_page(width=width)
    page.tab.set_viewport_size({"width": width, "height": 1080})
    scroll = page.tab.eval_on_selector("#quota-box .sw-scroll", "s => [s.scrollWidth, s.clientWidth]")
    cells = page.tab.evaluate(CELLS)
    assert len(cells) == 13 * 5
    assert scroll[0] <= scroll[1], scroll
    assert [cell["text"] for cell in cells if cell["paintsOut"]] == []
    assert [
        cell
        for cell in cells
        if cell["clipped"] and (not cell["ellipsis"] or cell["control"] or cell["tip"] != cell["text"])
    ] == []


@pytest.mark.feature("swarm-quota-grid-layout")
def test_the_quota_table_turns_to_its_fixed_grid_at_the_design_record_desktop_width(
    routing_page: Callable[..., Any],
) -> None:
    page = routing_page(width=TABLET)
    layouts = []
    for width in (TABLET, TABLET + 1):
        page.tab.set_viewport_size({"width": width, "height": 1080})
        layouts.append(page.tab.eval_on_selector("#quota-table", "t => getComputedStyle(t).tableLayout"))
    assert layouts == ["auto", "fixed"]
