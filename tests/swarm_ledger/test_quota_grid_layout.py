"""Swarm tab quota table at laptop widths: fixed grid from 1024, where the design record's tablet width ends, clipped cells end in an ellipsis with their text on hover."""

import json
from collections.abc import Callable, Iterator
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
() => {
  const heads = [...document.querySelectorAll('#quota-table th')];
  const nowrapEllipsis = (el) => {
    const style = getComputedStyle(el);
    return style.overflowX === 'hidden' && style.textOverflow === 'ellipsis' && style.whiteSpace === 'nowrap';
  };
  return [...document.querySelectorAll('#quota-table th, #quota-table td')].map((cell) => {
    const style = getComputedStyle(cell);
    const box = cell.getBoundingClientRect();
    const ink = document.createRange();
    ink.selectNodeContents(cell);
    const inkRight = ink.getBoundingClientRect().right;
    const painted = style.overflowX === 'visible' ? inkRight : Math.min(inkRight, box.right);
    const next = heads.includes(cell) ? heads[heads.indexOf(cell) + 1] : null;
    const clipped = [cell, ...cell.querySelectorAll('*')].filter((el) => !el.matches('.sr-only') && el.scrollWidth > el.clientWidth);
    return {
      text: cell.textContent.replace(/\\s+/g, ' ').trim(),
      tip: (window.ledgerTip(cell) || '').replace(/\\s+/g, ' ').trim(),
      paintsOut: painted > box.right + 0.5,
      overlapsNext: Boolean(next) && painted > next.getBoundingClientRect().left + 0.5,
      clipped: clipped.length > 0,
      ellipsis: clipped.every((el) => !el.matches('input, select, textarea') && nowrapEllipsis(el)),
      control: clipped.some((el) => el.matches('input, select, textarea') || Boolean(el.querySelector('input, select, textarea'))),
    };
  });
}
"""


STATES = {
    "cap set": routing.SETTINGS,
    "no cap": {"claude-api-weight": 10, "codex-api-weight": 0},
    "failed read": None,
}


@pytest.fixture
def quota_page(browser: Any) -> Iterator[Callable[[dict[str, int] | None, int], Any]]:
    """Open the quota table with the given routing settings, None for a failed read, once its inputs have settled."""
    pages = []

    def make(settings: dict[str, int] | None, width: int) -> Any:
        page = routing.RoutingPage(browser, routing.payload(), width, settings)
        page.tab.wait_for_function(
            "(off) => { const input = document.querySelector('#swarm-quota input[data-routing=\"claude-api-weight\"]');"
            " return Boolean(input) && input.disabled === off; }",
            arg=settings is None,
            timeout=3000,
        )
        pages.append(page)
        return page

    yield make
    for page in pages:
        assert page.errors == []
        page.context.close()


@pytest.mark.feature("swarm-quota-grid-layout")
@pytest.mark.parametrize("state", STATES)
@pytest.mark.parametrize("width", [1024, 1366])
def test_quota_cells_that_do_not_fit_end_in_an_ellipsis_with_their_text_on_hover(
    quota_page: Callable[[dict[str, int] | None, int], Any], width: int, state: str
) -> None:
    page = quota_page(STATES[state], width)
    page.tab.set_viewport_size({"width": width, "height": 1080})
    scroll = page.tab.eval_on_selector("#quota-box .sw-scroll", "s => [s.scrollWidth, s.clientWidth]")
    cells = page.tab.evaluate(CELLS)
    assert len(cells) == 13 * 5
    assert scroll[0] <= scroll[1], scroll
    assert [cell["text"] for cell in cells if cell["paintsOut"] or cell["overlapsNext"]] == []
    assert [
        cell
        for cell in cells
        if cell["clipped"] and (not cell["ellipsis"] or cell["control"] or cell["tip"] != cell["text"])
    ] == []


@pytest.mark.feature("swarm-quota-grid-layout")
def test_the_quota_table_turns_to_its_fixed_grid_at_1024_where_the_design_record_tablet_width_ends(
    routing_page: Callable[..., Any],
) -> None:
    page = routing_page(width=TABLET)
    layouts = []
    for width in (TABLET, TABLET + 1):
        page.tab.set_viewport_size({"width": width, "height": 1080})
        layouts.append(page.tab.eval_on_selector("#quota-table", "t => getComputedStyle(t).tableLayout"))
    assert TABLET + 1 == 1024
    assert layouts == ["auto", "fixed"]
