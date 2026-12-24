from typing import Any

import pytest

from tests.swarm_ledger.test_freeze_page import DOC, browser, focus, page

__all__ = ["browser", "page"]
EVERY_TASK_HELD = {"freezes": [], "watched": True, "doc": {"phases": DOC["phases"][:3]}}


def present(tab: Any, *ids: str) -> list[bool]:
    return tab.evaluate("(ids) => ids.map((id) => !!document.getElementById(id))", list(ids))


def hide_held(tab: Any) -> None:
    tab.click("#frozen-view")
    tab.wait_for_function("() => document.querySelector('#frozen-view').getAttribute('aria-pressed') === 'true'")


def toggle_state(tab: Any) -> list[str]:
    return tab.evaluate(
        "() => { const b = document.querySelector('#frozen-view'); return [b.getAttribute('aria-pressed'), b.textContent]; }"
    )


@pytest.mark.browser
def test_the_toggle_starts_off_and_shows_every_row(page: tuple[Any, dict[str, Any]]) -> None:
    tab, _ = page
    assert toggle_state(tab) == ["false", "Hide frozen"]
    assert present(tab, "item-tasks-t1", "item-tasks-t2", "item-tasks-t3") == [True, True, True]


@pytest.mark.parametrize("page", [[focus("phases/p1")]], indirect=True)
@pytest.mark.browser
def test_hiding_drops_the_held_rows_and_counts_them(page: tuple[Any, dict[str, Any]]) -> None:
    tab, _ = page
    hide_held(tab)
    assert toggle_state(tab) == ["true", "Show all"]
    tab.wait_for_function("() => !document.getElementById('item-tasks-t2')")
    assert present(tab, "item-tasks-t1", "item-tasks-t2", "item-tasks-t3", "item-tasks-t5") == [
        True,
        False,
        True,
        True,
    ]
    assert present(tab, "item-plans-hier", "item-plans-v2") == [True, False]
    assert tab.locator("#tasks-count").text_content().endswith(" · 3 visible · 1 hidden")


@pytest.mark.parametrize("page", [EVERY_TASK_HELD], indirect=True)
@pytest.mark.browser
def test_a_plan_whose_rows_are_all_hidden_hides_with_them(page: tuple[Any, dict[str, Any]]) -> None:
    tab, _ = page
    hide_held(tab)
    tab.wait_for_function("() => !document.getElementById('item-tasks-t1')")
    assert present(tab, "item-plans-hier", "item-phases-p1", "item-tasks-t1", "item-tasks-t3") == [
        False,
        False,
        False,
        False,
    ]
    assert tab.locator("#tasks .empty").text_content() == "All items are hidden."


@pytest.mark.parametrize("page", [[focus("plans/hier")]], indirect=True)
@pytest.mark.browser
def test_show_all_brings_the_held_rows_back(page: tuple[Any, dict[str, Any]]) -> None:
    tab, _ = page
    hide_held(tab)
    tab.click("#frozen-view")
    tab.wait_for_function("() => !!document.getElementById('item-tasks-t2')")
    assert toggle_state(tab) == ["false", "Hide frozen"]
    assert "hidden" not in tab.locator("#tasks-count").text_content()


@pytest.mark.parametrize("page", [[focus("plans/hier")]], indirect=True)
@pytest.mark.browser
def test_the_choice_survives_a_reload(page: tuple[Any, dict[str, Any]]) -> None:
    tab, _ = page
    hide_held(tab)
    slug = tab.evaluate("() => document.querySelector('meta[name=ledger-slug]').content")
    assert tab.evaluate("(k) => localStorage.getItem(k)", f"plan-ledger:{slug}:hide-frozen") == "true"
    tab.reload()
    tab.wait_for_function("() => document.querySelector('#frozen-view').getAttribute('aria-pressed') === 'true'")
    assert toggle_state(tab) == ["true", "Show all"]


@pytest.mark.parametrize("page", [[focus("plans/hier")]], indirect=True)
@pytest.mark.browser
def test_jumping_to_a_hidden_task_reveals_it(page: tuple[Any, dict[str, Any]]) -> None:
    tab, _ = page
    hide_held(tab)
    tab.wait_for_function("() => !document.getElementById('item-tasks-t2')")
    tab.evaluate(
        """() => import(new URL("outline.js", document.querySelector("script[type=module][src$='/js/main.js']").src))
          .then((m) => m.revealTarget("item-tasks-t2"))"""
    )
    tab.wait_for_function("() => !!document.getElementById('item-tasks-t2')")
    assert present(tab, "item-tasks-t1", "item-tasks-t2") == [True, True]
