from typing import Any

import pytest
from playwright.sync_api import Page, expect

from tests.swarm_ledger.ledger_page import fulfill_events
from tests.swarm_ledger.test_tabs import SWARM, browser, tab

__all__ = ["browser", "tab"]


def show(tab: Page, agents: list[dict[str, Any]]) -> None:
    status = {**SWARM, "agents": agents}
    tab.route("**/api/v1/**", lambda route: fulfill_events(route, swarm=status))
    tab.reload()
    tab.get_by_role("tab", name="Swarm", exact=False).click()
    expect(tab.locator("#capacity-roles [data-role]").first).to_be_visible()


@pytest.mark.browser
@pytest.mark.feature("capacity-expert-slave-classes")
def test_existing_capacity_counts_keep_profiles_and_finished_filter(tab: Page) -> None:
    show(
        tab,
        [
            {"name": "one", "lane": "eng", "profile": "frontend", "agent_class": "expert"},
            {"name": "two", "lane": "eng", "profile": "frontend", "state": "finished"},
            {"name": "expert-impostor", "lane": "eng", "profile": "engineer", "agent_class": "engineer"},
            {"name": "slave-impostor", "lane": "ci", "agent_class": "ci"},
            {"name": "three", "lane": "plan"},
            {"name": "four", "lane": "dispatch"},
            {"name": "five", "lane": "master"},
        ],
    )
    counts = tab.locator("#capacity-roles").evaluate(
        """el => Object.fromEntries([...el.querySelectorAll('[data-role]')]
        .filter(row => !['expert', 'slave'].includes(row.dataset.role))
        .map(row => [row.dataset.role, row.querySelector('[data-role-count]').textContent]))"""
    )
    assert counts == {
        "engineer": "1",
        "frontend": "1",
        "qa": "0",
        "documentation": "0",
        "cicd": "1",
        "planner": "1",
        "dispatcher": "1",
        "master": "1",
    }


@pytest.mark.browser
@pytest.mark.feature("capacity-expert-slave-classes")
def test_capacity_counts_experts_and_slaves_by_their_resolved_class(tab: Page) -> None:
    show(
        tab,
        [
            {"name": "one", "lane": "expert", "profile": "specialist", "agent_class": "expert"},
            {"name": "two", "lane": "eng", "profile": "frontend", "agent_class": "expert"},
            {"name": "three", "lane": "expert", "agent_class": "expert", "state": "starting"},
            {"name": "four", "lane": "slave", "profile": "specialist", "agent_class": "slave"},
            {"name": "five", "lane": "expert", "agent_class": "expert", "state": "finished"},
            {"name": "six", "lane": "slave", "agent_class": "slave", "state": "finished"},
            {"name": "expert-pretender", "lane": "eng", "profile": "expert", "agent_class": "engineer"},
            {"name": "slave-pretender", "lane": "eng", "profile": "slave", "agent_class": "engineer"},
        ],
    )
    for role, count in (("expert", "3"), ("slave", "1")):
        row = tab.locator(f'#capacity-roles [data-lane="{role}"] [data-role="{role}"]')
        expect(row).to_have_count(1)
        expect(row.locator("[data-role-count]")).to_have_count(1)
        expect(row.locator("[data-role-count]")).to_have_text(count)
        expect(row.locator(".sw-role-name")).to_have_text(role)


@pytest.mark.browser
@pytest.mark.feature("capacity-expert-slave-classes")
def test_specialist_counts_show_zero_and_update_with_the_status(tab: Page) -> None:
    show(tab, [])
    for role in ("expert", "slave"):
        expect(tab.locator(f'#capacity-roles [data-role="{role}"] [data-role-count]')).to_have_text("0")
    tab.evaluate("""async () => {
        const main = document.querySelector('script[type="module"]').src;
        const { renderRoles } = await import(new URL('./roles.js', main).href);
        renderRoles({agents: [{name: 'one', lane: 'slave', agent_class: 'slave'}]});
    }""")
    expect(tab.locator('#capacity-roles [data-lane="slave"] [data-role-count]')).to_have_text("1")
    expect(tab.locator('#capacity-roles [data-lane="expert"] [data-role-count]')).to_have_text("0")
