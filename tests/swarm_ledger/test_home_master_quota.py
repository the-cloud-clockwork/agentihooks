"""The HOME Resource Monitor's Master Quota row, rendered by chromium from the monitor read."""

import contextlib
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts" / "swarm_ledger"))

from scripts.swarm_ledger import ledger_server as server  # noqa: E402
from tests.swarm_ledger.ledger_page import chromium, served  # noqa: E402

LONG = "nestor_coltatthecloudclockwork_com"
MONITOR = {
    "agents": {"total": 1, "of": 1, "claude": 1, "codex": 0},
    "swarms": {"running": 1},
    "hives": {"live": 1, "measured": 0, "rows": [{"name": "swarm-master", "agents": 1}]},
    "cpu": {"used": 0, "cores": 0},
    "memory": {"used_mb": 0, "total_mb": 0},
}
ROW = {
    "slug": "sw",
    "title": "Ledger",
    "overview": "",
    "size": 1,
    "open": 0,
    "done": 0,
    "closed_at": 0,
    "updated_at": 0,
}
ROWS_JS = (
    "els => els.map(e => [e.querySelector('dt').textContent, e.querySelector('dd').textContent,"
    " e.querySelector('dd').title])"
)


@contextlib.contextmanager
def listed() -> Iterator[None]:
    with (
        patch.object(server, "ledger_summaries", return_value=[ROW]),
        patch.object(server, "bin_summaries", return_value=[]),
        patch.object(server, "swarm_state", return_value="running"),
        patch.object(server.ledger_bin, "entries", return_value={}),
    ):
        yield


@pytest.fixture(scope="module")
def browser() -> Iterator[Any]:
    with chromium() as launched:
        yield launched


def monitor_rows(browser: Any, masters: list[dict[str, str]] | None) -> tuple[list[list[str]], str]:
    data = {**MONITOR, **({"masters": masters} if masters is not None else {})}
    with listed(), served(server) as base:
        page = browser.new_page(viewport={"width": 1920, "height": 1080})
        page.route("**/api/v1/monitor", lambda route: route.fulfill(json={"data": data, "revision": "r"}))
        page.goto(base + "/")
        page.wait_for_function("() => document.querySelector('.monitor[data-stale=no]')")
        rows = page.eval_on_selector_all(".monitor .fm[data-key=master], .monitor .fm[data-master]", ROWS_JS)
        overflow = page.eval_on_selector(".fm[data-key=master] dd", "el => getComputedStyle(el).textOverflow")
        page.close()
    return rows, overflow


@pytest.mark.feature("home-master-quota")
@pytest.mark.parametrize(
    ("masters", "rows"),
    [
        ([{"swarm": "sw", "quota": LONG}], [["Master Quota", LONG, LONG]]),
        ([{"swarm": "sw", "quota": "API"}], [["Master Quota", "API", "API"]]),
        ([], [["Master Quota", "none", ""]]),
        (None, [["Master Quota", "none", ""]]),
        (
            [{"swarm": "other", "quota": "API"}, {"swarm": "sw", "quota": LONG}],
            [["Master Quota", "2 swarms", ""], ["other", "API", "API"], ["sw", LONG, LONG]],
        ),
    ],
)
@pytest.mark.browser
def test_home_shows_the_front_door_master_quota_from_the_monitor_read(
    browser: Any, masters: list[dict[str, str]] | None, rows: list[list[str]]
) -> None:
    assert monitor_rows(browser, masters) == (rows, "ellipsis")


@pytest.mark.feature("monitor-answers-stored-reading")
@pytest.mark.parametrize(
    ("age_ms", "stale", "tip"), [(4000, "no", ""), (45000, "yes", "These figures were read 45 seconds ago")]
)
@pytest.mark.browser
def test_home_shows_the_stored_rows_with_their_age_and_dims_an_old_reading(
    browser: Any, age_ms: int, stale: str, tip: str
) -> None:
    reply = {"data": MONITOR, "age_ms": age_ms, "revision": "r"}
    with listed(), served(server) as base:
        page = browser.new_page(viewport={"width": 1920, "height": 1080})
        page.route("**/api/v1/monitor", lambda route: route.fulfill(json=reply))
        page.goto(base + "/")
        page.wait_for_function("() => document.querySelector('.monitor[data-stale]')")
        agents = page.text_content(".monitor .fm[data-key=agents] dd")
        shown = page.eval_on_selector(".monitor", "el => [el.dataset.stale, el.dataset.tip]")
        page.close()
    assert agents == "1"
    assert shown == [stale, tip]


AGENTS_JS = """els => els.map(el => {
  const dd = el.querySelector('dd'), figure = dd.querySelector('.starting');
  const inside = [...el.querySelectorAll('dt, dd, .starting')].every(part => {
    const box = part.getBoundingClientRect(), row = el.getBoundingClientRect();
    return box.left >= row.left - 0.5 && box.right <= row.right + 0.5 && (part === figure || part.scrollWidth <= part.clientWidth + 1);
  });
  return [dd.firstChild.textContent, figure ? figure.textContent : null, inside];
})"""


@pytest.mark.feature("monitor-running-beside-starting")
@pytest.mark.parametrize("width", [1920, 1000, 375])
@pytest.mark.parametrize(
    ("starting", "shown"),
    [
        (3, [["2", "+3 starting", True], ["2", "+3", True]]),
        (0, [["2", None, True], ["2", None, True]]),
        (None, [["2", None, True], ["2", None, True]]),
    ],
)
@pytest.mark.browser
def test_home_shows_the_starting_sessions_beside_the_running_ones_only_when_there_are_any(
    browser: Any, starting: int | None, shown: list[list[Any]], width: int
) -> None:
    agents: dict[str, Any] = {"total": 2, "of": 1, "claude": 1, "codex": 1}
    row: dict[str, Any] = {"name": "swarm-hive-003", "agents": 2}
    if starting is not None:
        agents["starting"] = row["starting"] = starting
    data = {**MONITOR, "agents": agents, "hives": {"live": 1, "measured": 0, "rows": [row]}}
    with listed(), served(server) as base:
        page = browser.new_page(viewport={"width": width, "height": 1080})
        page.route("**/api/v1/monitor", lambda route: route.fulfill(json={"data": data, "age_ms": 0, "revision": "r"}))
        page.goto(base + "/")
        page.wait_for_function("() => document.querySelector('.monitor[data-stale=no]')")
        rows = page.eval_on_selector_all(".monitor .fm[data-key=agents], .monitor .fm[data-hive]", AGENTS_JS)
        page.close()
    assert rows == shown


@pytest.mark.feature("hive-names-on-page")
@pytest.mark.parametrize("width", [1920, 375])
@pytest.mark.browser
def test_home_lists_each_hive_of_the_monitor_by_name_and_shows_no_id(browser: Any, width: int) -> None:
    from tests.swarm_ledger.test_api_monitor import ROOT, Store, ports_for, seat, viewed

    coded, stray = "06db8fa06259f56a", "0e6c139894bc3d24"
    seats = {"one": [seat("engineer@1", hive=coded), seat("engineer@2", hive=stray)]}
    hives = [ROOT, {"id": coded, "name": "hive-jr63", "ui": "no", "live": True}]
    data = viewed(Store({"one": "running"}, seats), *ports_for(hives, {}))
    with listed(), served(server) as base:
        page = browser.new_page(viewport={"width": width, "height": 1080})
        page.route("**/api/v1/monitor", lambda route: route.fulfill(json={"data": data, "age_ms": 0, "revision": "r"}))
        page.goto(base + "/")
        page.wait_for_function("() => document.querySelector('.monitor[data-stale=no]')")
        names = page.eval_on_selector_all(".monitor .fm[data-hive] dt", "els => els.map(el => el.textContent)")
        shown = page.eval_on_selector("body", "el => el.outerHTML")
        page.close()
    assert names == ["swarm-master", "hive-jr63", "unnamed hive"]
    assert coded not in shown
    assert stray not in shown
