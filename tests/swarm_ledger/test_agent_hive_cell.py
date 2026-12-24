from typing import Any

import pytest

from tests.swarm_ledger.test_swarm_layout import browser, open_page, status  # noqa: F401


@pytest.mark.browser
def test_the_agents_table_names_each_agents_hive_under_its_name(open_page):  # noqa: F811
    payload = status()
    payload["agents"][0].update(hive="root", hive_name="workstation")
    payload["agents"][1].update(hive="06db8fa06259f56a", hive_name="desk")
    page = open_page(payload, width=1920)
    page.tab.set_viewport_size({"width": 1920, "height": 1080})
    subs = page.tab.eval_on_selector_all(
        "#swarm-agents tr td:first-child .sw-sub", "els => els.map(el => [el.closest('tr').id, el.textContent])"
    )
    assert subs == [["agent-master-1", "luna"], ["agent-master-1", "workstation"], ["agent-eng-58", "desk"]]


@pytest.mark.feature("hive-names-on-page")
@pytest.mark.parametrize("width", [1920, 375])
@pytest.mark.browser
def test_an_agents_hive_reads_by_name_or_as_unnamed_and_its_id_shows_nowhere(open_page: Any, width: int) -> None:  # noqa: F811
    payload = status()
    payload["agents"][0].update(hive="06db8fa06259f56a", hive_name="hive-jr63")
    payload["agents"][1].update(hive="0e6c139894bc3d24")
    page = open_page(payload, width=width)
    subs = page.tab.eval_on_selector_all(
        "#swarm-agents tr td:first-child .sw-sub", "els => els.map(el => el.textContent)"
    )
    assert subs == ["luna", "hive-jr63", "unnamed hive"]
    tips = page.tab.eval_on_selector_all("#swarm-agents tr td:first-child", "els => els.map(el => el.dataset.tip)")
    assert [tip.endswith(name) for tip, name in zip(tips, ("hive-jr63", "unnamed hive"), strict=True)] == [True, True]
    shown = page.tab.eval_on_selector("body", "el => el.outerHTML")
    assert "06db8fa06259f56a" not in shown
    assert "0e6c139894bc3d24" not in shown


@pytest.mark.browser
def test_an_agent_without_a_hive_shows_no_hive_line(open_page):  # noqa: F811
    page = open_page(status(), width=1920)
    assert page.tab.eval_on_selector_all("#agent-eng-58 td:first-child .sw-sub", "els => els.length") == 0
