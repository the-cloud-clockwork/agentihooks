from collections.abc import Callable
from typing import Any

import pytest
from playwright.sync_api import expect

from tests.swarm_ledger import test_swarm_layout as layout

browser = layout.browser
open_page = layout.open_page

LANES = ("eng", "ci", "plan")


def scaling_page(open_page, scaling, ceilings=None, held=()):
    payload = layout.status()
    payload["config"]["scaling"] = scaling
    if ceilings:
        payload["config"] |= {"lane_ceilings": ceilings, "held_lanes": held}
    return open_page(payload, width=1920)


def pressed(page):
    return page.tab.eval_on_selector_all(
        "#swarm-scaling button", "bs => bs.map(b => [b.textContent, b.getAttribute('aria-pressed')])"
    )


@pytest.mark.browser
def test_auto_scaling_shows_the_ceilings_read_only_with_no_steppers(open_page: Callable[..., Any]) -> None:
    page = scaling_page(open_page, "auto", {"eng": 6, "ci": 2, "plan": 1})
    assert pressed(page) == [["auto", "true"], ["manual", "false"], ["quota", "false"]]
    assert_ceilings_read_only(page)


@pytest.mark.feature("ledger-page-quota-scaling")
@pytest.mark.browser
def test_quota_scaling_shows_quota_pressed_and_the_ceilings_read_only(open_page: Callable[..., Any]) -> None:
    page = scaling_page(open_page, "quota", {"eng": 6, "ci": 2, "plan": 1})
    assert pressed(page) == [["auto", "false"], ["manual", "false"], ["quota", "true"]]
    assert_ceilings_read_only(page)


def assert_ceilings_read_only(page: layout.Page) -> None:
    for lane, value in zip(LANES, ("6", "2", "1"), strict=True):
        field = page.tab.locator(f"#cap-{lane}")
        expect(field).to_have_value(value)
        assert field.evaluate("f => f.readOnly")
        for step in ("down", "up"):
            expect(page.tab.locator(f'[data-swarm="{lane}_{step}"]')).to_be_hidden()
    expect(page.tab.locator("#cap-masters")).to_be_editable()


@pytest.mark.feature("swarm-lane-cap-held-by-store")
@pytest.mark.browser
def test_auto_scaling_names_the_set_cap_of_a_held_lane_alone(open_page: Callable[..., Any]) -> None:
    page = scaling_page(open_page, "auto", {"eng": 6, "ci": 2, "plan": 1}, held=["plan"])
    cap = layout.status()["config"]["max_plan"]
    expect(page.tab.locator("#cap-plan")).to_have_value("1")
    expect(page.tab.locator("#cap-plan")).to_have_attribute("data-tip", f"set cap {cap} · plan floor 1")
    expect(page.tab.locator("#cap-eng")).to_have_attribute("data-tip", "autoscale")


@pytest.mark.browser
def test_auto_without_a_decision_reads_the_configured_caps(open_page):
    page = scaling_page(open_page, "auto")
    expect(page.tab.locator("#cap-eng")).to_have_value("3")
    assert page.tab.locator("#cap-eng").evaluate("f => f.readOnly")


@pytest.mark.browser
def test_manual_scaling_keeps_the_caps_editable(open_page: Callable[..., Any]) -> None:
    page = scaling_page(open_page, "manual", {"eng": 6, "ci": 2, "plan": 1})
    assert pressed(page) == [["auto", "false"], ["manual", "true"], ["quota", "false"]]
    expect(page.tab.locator("#cap-eng")).to_have_value("3")
    expect(page.tab.locator("#cap-eng")).to_be_editable()
    expect(page.tab.locator('[data-swarm="eng_up"]')).to_be_visible()


@pytest.mark.feature("ledger-page-quota-scaling")
@pytest.mark.parametrize(("current", "chosen"), [("auto", "manual"), ("auto", "quota"), ("quota", "auto")])
@pytest.mark.browser
def test_the_switch_sends_the_scaling_mode(open_page: Callable[..., Any], current: str, chosen: str) -> None:
    page = scaling_page(open_page, current, {"eng": 6, "ci": 2, "plan": 1})
    page.tab.locator(f'#swarm-scaling button[data-scaling="{chosen}"]').click(timeout=5000)
    for _ in range(100):
        if page.puts:
            break
        page.tab.wait_for_timeout(100)
    assert page.puts == [{"action": "set", "scaling": chosen}]
