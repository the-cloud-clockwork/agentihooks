"""The page side of a ledger's life: HOME, archive and bin with the Active check, and the check in the swarm tab."""

import json
import subprocess
from collections.abc import Callable, Iterator
from typing import Any

import pytest
from playwright.sync_api import Locator, Page, Route, expect

from scripts.swarm_ledger import ledger_server as server
from tests.swarm_ledger.ledger_page import MODULES, served, shell_html
from tests.swarm_ledger.test_caps_columns import browser as chromium_browser
from tests.swarm_ledger.test_swarm_layout import NOW_MS
from tests.swarm_ledger.test_swarm_layout import Page as SwarmPage
from tests.swarm_ledger.test_swarm_layout import status as swarm_status

browser = chromium_browser
MINUTE = 60_000
HOUR = 60 * MINUTE
DAY = 24 * HOUR
TIPS = {"home_hours": 8, "archive_days": 7, "paused_days": 30, "bin_days": 30}
WIDE = {"viewport": {"width": 1920, "height": 1080}}
PHONE = {"viewport": {"width": 390, "height": 844}, "has_touch": True, "is_mobile": True}
VIEWS = {"home": "/", "archive": "/?view=archive", "bin": "/?view=bin"}


def row(slug: str, **more: Any) -> dict[str, Any]:
    base = {"slug": slug, "title": f"Ledger {slug}", "overview": f"Overview {slug}", "size": "swarm"}
    base = {**base, "open": 1, "done": 2, "closed_at": 0, "updated_at": NOW_MS - HOUR, "created_at": NOW_MS - 3 * HOUR}
    return {**base, "swarm": "running", **more}


def lists() -> dict[str, list[dict[str, Any]]]:
    return {
        "ledgers": [
            row("test", active=False, leaves_at=NOW_MS + 5 * HOUR),
            row("last", active=False, leaves_at=NOW_MS + 41 * MINUTE, updated_at=NOW_MS - 2 * HOUR),
            row("work", active=True, leaves_at=None, created_at=NOW_MS - 9 * DAY, updated_at=NOW_MS - 3 * HOUR),
            row(
                "rest",
                active=True,
                leaves_at=NOW_MS + 22 * DAY,
                swarm="paused",
                closed_at=1,
                updated_at=NOW_MS - 8 * DAY,
            ),
        ],
        "archive": [
            row("old", active=False, archived_at=NOW_MS - DAY, leaves_at=NOW_MS + 6 * DAY),
            row("kept", active=True, archived_at=NOW_MS - 40 * DAY, leaves_at=None),
        ],
        "bin": [row("gone", active=False, deleted_at=NOW_MS - DAY, days_left=29)],
    }


class Home:
    """HOME, the archive or the bin over canned lists, recording every action the page sends."""

    def __init__(self, page: Page) -> None:
        self.page, self.lists, self.sent, self.fails = page, lists(), [], False
        for name in self.lists:
            page.route(f"**/api/v1/{name}?*", self.answer(name))
        page.route("**/api/v1/tips", lambda route: route.fulfill(json={"data": TIPS}))
        page.route("**/api/v1/bin/actions", self.act)
        page.add_init_script(f"Date.now = () => {NOW_MS};")

    def answer(self, name: str) -> Callable[[Route], None]:
        return lambda route: route.fulfill(json={"data": self.lists[name], "next_cursor": None})

    def act(self, route: Route) -> None:
        body: dict[str, str] = json.loads(route.request.post_data or "{}")
        self.sent.append((body["action"], body["slug"]))
        if self.fails:
            return route.fulfill(status=500, body="private server traceback")
        for item in (*self.lists["ledgers"], *self.lists["archive"]):
            if item["slug"] == body["slug"] and body["action"] in ("activate", "deactivate"):
                on = body["action"] == "activate"
                item.update(active=on, leaves_at=None if on else NOW_MS + 8 * HOUR)
        return route.fulfill(json={"ok": True})

    def open(self, view: str = "home") -> "Home":
        self.page.goto(VIEWS[view])
        self.page.locator("li.row").first.wait_for()
        return self

    def row(self, slug: str) -> Locator:
        return self.page.locator("li.row").filter(has=self.page.locator(f'a[href="/{slug}"]'))

    def check(self, slug: str) -> Locator:
        return self.page.get_by_role("checkbox", name=f"Active: Ledger {slug}", exact=True)


@pytest.fixture
def open_home(browser: Any) -> Iterator[Callable[..., Home]]:
    contexts: list[Any] = []
    errors: list[str] = []
    with served(server) as base:

        def make(view: str = "home", **options: Any) -> Home:
            context = browser.new_context(base_url=base, **(options or WIDE))
            context.set_default_timeout(5000)
            contexts.append(context)
            page = context.new_page()
            page.on("pageerror", lambda error: errors.append(str(error)))
            return Home(page).open(view)

        yield make
        for context in contexts:
            context.close()
    assert errors == []


@pytest.mark.feature("ledger-layers-page")
def test_a_home_row_shows_the_check_and_how_long_the_ledger_still_stays(open_home: Callable[..., Home]) -> None:
    home = open_home()
    shown = {"test": "archive in 5 h", "last": "archive in 41 min", "work": "stays: active", "rest": "archive in 22 d"}
    for slug, text in shown.items():
        expect(home.row(slug).locator(".leaves")).to_have_text(text, use_inner_text=True)
        expect(home.check(slug)).to_be_checked(checked=slug in ("work", "rest"))
        expect(home.check(slug)).to_have_accessible_description(text)
    expect(home.page.locator("label.soon")).to_have_count(1)
    expect(home.page.locator("#life-rule")).to_have_text(
        "Check Active and a ledger stays here until it has been paused or untouched for 30 days. "
        "Without the check it goes to the archive after 8 hours and its swarm stops."
    )


@pytest.mark.feature("ledger-layers-page")
def test_the_archive_lists_since_when_when_it_leaves_and_both_ways_out(open_home: Callable[..., Home]) -> None:
    home = open_home("archive")
    expect(home.page.get_by_role("heading", name="ARCHIVE")).to_be_visible()
    expect(home.page.locator("#total")).to_have_text("2 ledgers")
    since = home.page.evaluate("(at) => new Date(at).toLocaleDateString('sv')", NOW_MS - DAY)
    expect(home.row("old").locator(".deleted")).to_have_text(since)
    expect(home.row("old").locator(".leaves")).to_have_text("to the bin in 6 d", use_inner_text=True)
    expect(home.row("kept").locator(".leaves")).to_have_text("stays: active", use_inner_text=True)
    expect(home.page.locator("#life-rule")).to_have_text(
        "Without the Active check a ledger goes to the bin after 7 days. "
        "With it, the ledger stays here until you move it."
    )
    home.page.get_by_role("button", name="Restore Ledger old to HOME", exact=True).click()
    expect(home.page.get_by_role("status")).to_contain_text("restored to HOME")
    expect(home.page.get_by_role("status")).to_contain_text("Check Active there within 8 hours to keep it.")
    home.page.get_by_role("button", name="Move Ledger kept to the bin", exact=True).click()
    home.page.get_by_role("button", name="Restore to HOME", exact=True).click()
    expect(home.page.get_by_role("status")).to_have_text("Ledger restored to HOME. Its swarm remains stopped.")
    assert home.sent == [("restore", "old"), ("delete", "kept"), ("restore", "kept")]


@pytest.mark.feature("ledger-layers-page")
def test_the_bin_says_it_deletes_for_good(open_home: Callable[..., Home]) -> None:
    home = open_home("bin")
    expect(home.page.locator("#life-rule")).to_have_text(
        "Everything here is deleted for good after 30 days. Restore brings a ledger back to HOME."
    )
    expect(home.page.get_by_role("checkbox")).to_have_count(0)


@pytest.mark.feature("ledger-layers-page")
@pytest.mark.parametrize("view", VIEWS)
def test_the_archive_button_sits_directly_above_the_bin_with_its_count(
    open_home: Callable[..., Home], view: str
) -> None:
    home = open_home(view)
    archive, trash = home.page.locator("#archive-fab"), home.page.locator("#bin-fab")
    upper, lower = archive.bounding_box(), trash.bounding_box()
    assert upper and lower
    assert upper["x"] == lower["x"]
    assert 0 <= lower["y"] - (upper["y"] + upper["height"]) <= 8
    expect(archive.locator(".count")).to_have_text("2")
    expect(trash.locator(".count")).to_have_text("1")
    links = home.page.get_by_role("navigation").get_by_role("link")
    names = links.evaluate_all(
        "(els) => els.map((el) => [el.getAttribute('aria-label'), el.getAttribute('aria-current')])"
    )
    here = {"home": "HOME", "archive": "Archive", "bin": "Bin"}[view]
    assert names == [[name, "page" if name == here else None] for name in ("HOME", "Archive", "Bin")][view == "home" :]


@pytest.mark.feature("ledger-layers-page")
def test_the_ways_between_the_three_views(open_home: Callable[..., Home]) -> None:
    page = open_home().page
    for link, heading in (("Archive", "ARCHIVE"), ("Bin", "BIN"), ("Archive", "ARCHIVE")):
        page.get_by_role("navigation").get_by_role("link", name=link).click()
        expect(page.get_by_role("heading", level=1)).to_have_text(heading)
    page.get_by_role("navigation").get_by_role("link", name="HOME").click()
    expect(page.get_by_role("heading", level=1)).to_have_text("HOME")


@pytest.mark.feature("ledger-layers-page")
def test_the_keyboard_sets_and_clears_the_check_and_keeps_its_place(open_home: Callable[..., Home]) -> None:
    home = open_home()
    home.check("test").focus()
    home.page.keyboard.press("Space")
    expect(home.row("test").locator(".leaves")).to_have_text("stays: active", use_inner_text=True)
    expect(home.check("test")).to_be_checked()
    expect(home.check("test")).to_be_focused()
    home.page.keyboard.press("Space")
    expect(home.row("test").locator(".leaves")).to_have_text("archive in 8 h", use_inner_text=True)
    expect(home.check("test")).to_be_focused()
    expect(home.page.get_by_role("status")).to_be_empty()
    assert home.sent == [("activate", "test"), ("deactivate", "test")]


@pytest.mark.feature("ledger-layers-page")
def test_a_refused_check_goes_back_and_offers_a_retry(open_home: Callable[..., Home]) -> None:
    home = open_home("archive")
    home.fails = True
    home.check("old").click()
    notice = home.page.get_by_role("status")
    expect(notice).to_contain_text("The Active check could not be set.")
    expect(notice).not_to_contain_text("private server traceback")
    expect(home.check("old")).not_to_be_checked()
    expect(home.check("old")).to_be_enabled()
    home.fails = False
    home.page.get_by_role("button", name="Retry", exact=True).click()
    expect(home.check("old")).to_be_checked()
    expect(notice).to_be_empty()
    assert home.sent == [("activate", "old")] * 2


@pytest.mark.feature("ledger-layers-page")
@pytest.mark.parametrize(
    ("view", "slug", "warning"),
    [
        ("home", "work", "more than 8 hours old, so it can go to the archive within a minute, and its swarm stops."),
        ("archive", "kept", "more than 7 days, so it goes to the bin within a minute."),
    ],
)
def test_clearing_the_check_of_a_ledger_whose_time_is_over_asks_first(
    open_home: Callable[..., Home], view: str, slug: str, warning: str
) -> None:
    home = open_home(view)
    expect(home.page.locator("#life-rule")).to_contain_text("30 days" if view == "home" else "7 days")
    asked: list[str] = []
    home.page.once("dialog", lambda dialog: (asked.append(dialog.message), dialog.dismiss()))
    home.check(slug).click()
    expect(home.check(slug)).to_be_checked()
    assert len(asked) == 1 and asked[0].endswith(warning)
    assert home.sent == []
    home.page.once("dialog", lambda dialog: dialog.accept())
    home.check(slug).click()
    expect(home.check(slug)).not_to_be_checked()
    assert home.sent == [("deactivate", slug)]


def test_a_list_that_changed_between_two_pages_is_read_again_from_its_start(open_home: Callable[..., Home]) -> None:
    home = open_home()
    replies = [(200, "r1:1"), (400, None), (200, "r2:1"), (409, None), (200, None)]
    asked: list[bool] = []

    def answer(route: Route) -> None:
        status, cursor = replies[len(asked)]
        asked.append("cursor=" in route.request.url)
        route.fulfill(status=status, json={"data": home.lists["ledgers"][:1], "next_cursor": cursor})

    home.page.route("**/api/v1/ledgers?*", answer)
    home.page.reload()
    expect(home.page.locator("li.row")).to_have_count(1)
    assert asked == [False, True, False, True, False]


def test_a_set_check_whose_list_cannot_be_read_again_says_so(open_home: Callable[..., Home]) -> None:
    home = open_home()
    home.page.route("**/api/v1/ledgers?*", lambda route: route.abort())
    home.page.once("dialog", lambda dialog: dialog.accept())
    home.check("work").click()
    notice = home.page.get_by_role("status")
    expect(notice).to_contain_text("The Active check is cleared. The list could not be refreshed.")
    home.page.unroute("**/api/v1/ledgers?*")
    home.page.route("**/api/v1/ledgers?*", home.answer("ledgers"))
    home.page.get_by_role("button", name="Retry", exact=True).click()
    expect(home.row("work").locator(".leaves")).to_have_text("archive in 8 h", use_inner_text=True)


def test_home_still_lists_its_ledgers_when_the_archive_cannot_be_counted(open_home: Callable[..., Home]) -> None:
    home = open_home()
    home.page.route("**/api/v1/archive?*", lambda route: route.fulfill(status=500, body="no"))
    home.page.reload()
    expect(home.page.locator("li.row")).to_have_count(4)
    expect(home.page.locator("#archive-fab .count")).to_have_count(0)
    expect(home.page.locator("#bin-fab .count")).to_have_text("1")


def test_an_empty_archive_says_what_comes_here(open_home: Callable[..., Home]) -> None:
    home = open_home()
    home.lists["archive"] = []
    home.page.goto(VIEWS["archive"])
    expect(home.page.locator("li.empty")).to_contain_text("The archive is empty.")
    expect(home.page.locator("#life-rule")).to_be_empty()
    home.page.get_by_role("link", name="Go to HOME").click()
    expect(home.page.get_by_role("heading", level=1)).to_have_text("HOME")


@pytest.mark.feature("ledger-layers-page")
@pytest.mark.parametrize("view", VIEWS)
def test_a_phone_shows_every_row_whole_with_controls_a_finger_can_hit(
    open_home: Callable[..., Home], view: str
) -> None:
    page = open_home(view, **PHONE).page
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    cut = page.locator(".leaves").evaluate_all("(els) => els.filter((el) => el.scrollWidth > el.clientWidth).length")
    assert cut == 0
    sizes = page.locator("li.row :is(.act, .life label), a.fab").evaluate_all(
        "(els) => els.map((el) => el.getBoundingClientRect().height)"
    )
    assert sizes and min(sizes) >= 44
    if view != "bin":
        expect(page.locator(".life-state").first).to_be_visible()
    page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
    last, nav = page.locator("li.row").last.bounding_box(), page.locator(".fabs").bounding_box()
    assert last and nav
    assert last["y"] + last["height"] <= nav["y"]


class LifePage(SwarmPage):
    """The swarm tab over a canned life read of its ledger: where it is, its check and when it leaves."""

    def __init__(self, browser: Any, life: dict[str, Any] | None, width: int = 1920, **options: Any) -> None:
        self.life, self.sent, self.fails, self.reads = life, [], False, 0
        super().__init__(browser, swarm_status(), width, **options)
        self.tab.set_default_timeout(5000)

    def route(self, route: Route, html: str) -> None:
        url = route.request.url
        if url.endswith("/life"):
            self.reads += 1
            return route.fulfill(json={"data": self.life}) if self.life else route.fulfill(status=404, body="no")
        if url.endswith("/api/v1/bin/actions"):
            body: dict[str, str] = json.loads(route.request.post_data or "{}")
            self.sent.append((body["action"], body["slug"]))
            if self.fails:
                return route.fulfill(status=502, body="no")
            on = body["action"] == "activate"
            self.life = {**(self.life or {}), "active": on, "leaves_at": None if on else NOW_MS + 8 * HOUR}
            return route.fulfill(json={"ok": True})
        return super().route(route, html)


@pytest.fixture
def open_life(browser: Any) -> Iterator[Callable[..., LifePage]]:
    pages: list[LifePage] = []

    def make(life: dict[str, Any] | None, width: int = 1920) -> LifePage:
        pages.append(LifePage(browser, life, width))
        return pages[-1]

    yield make
    for page in pages:
        assert page.errors == []
        page.context.close()


def life_of(where: str = "home", active: bool = False, leaves_at: int | None = None) -> dict[str, Any]:
    old = NOW_MS - 9 * DAY
    return {"where": where, "active": active, "leaves_at": leaves_at, "created_at": old, "archived_at": old}


@pytest.mark.feature("ledger-layers-page")
def test_the_swarm_tab_sets_the_check_and_reads_the_new_state(open_life: Callable[..., LifePage]) -> None:
    page = open_life(life_of(leaves_at=NOW_MS + 5 * HOUR))
    check, leaves = page.tab.get_by_role("checkbox", name="Active", exact=True), page.tab.locator("#life-when")
    expect(leaves).to_have_text("archive in 5 h")
    expect(check).not_to_be_checked()
    expect(page.tab.locator("#life-rule")).to_contain_text("Checked, this swarm stays")
    expect(page.tab.locator("#life-rule")).to_contain_text("Unchecked, it goes to the archive")
    check.focus()
    page.tab.keyboard.press("Space")
    expect(leaves).to_have_text("stays: active")
    expect(check).to_be_checked()
    expect(check).to_be_focused()
    page.tab.once("dialog", lambda dialog: dialog.dismiss())
    check.click()
    expect(check).to_be_checked()
    assert len(page.sent) == 1
    page.tab.once("dialog", lambda dialog: dialog.accept())
    check.click()
    expect(leaves).to_have_text("archive in 8 h")
    expect(check).not_to_be_checked()
    slug = page.tab.locator('meta[name="ledger-slug"]').get_attribute("content")
    assert page.sent == [("activate", slug), ("deactivate", slug)]
    assert page.reads == 3
    assert page.puts == []


@pytest.mark.feature("ledger-layers-page")
def test_the_swarm_tab_puts_a_refused_check_back_and_says_why(open_life: Callable[..., LifePage]) -> None:
    page = open_life(life_of(leaves_at=NOW_MS + 30 * MINUTE))
    expect(page.tab.locator("#life-when")).to_have_class("soon")
    page.fails = True
    page.tab.locator("#life-active").click()
    expect(page.tab.locator("#swarm-note")).to_contain_text("Could not set the active check: server answered 502.")
    expect(page.tab.locator("#life-active")).not_to_be_checked()
    expect(page.tab.locator("#life-when")).to_have_text("archive in 30 min")
    page.fails = False
    page.tab.locator("#life-active").click()
    expect(page.tab.locator("#swarm-note")).to_be_empty()
    expect(page.tab.locator("#life-when")).to_have_text("stays: active")


def test_the_swarm_tab_names_an_unreachable_server(open_life: Callable[..., LifePage]) -> None:
    page = open_life(life_of())
    page.tab.route("**/api/v1/bin/actions", lambda route: route.abort())
    page.tab.locator("#life-active").click()
    expect(page.tab.locator("#swarm-note")).to_contain_text("ledger server unreachable")


@pytest.mark.parametrize(
    ("life", "rule", "leaves", "enabled"),
    [
        (life_of("archive", False, NOW_MS + 6 * DAY), "In the archive.", "to the bin in 6 d", True),
        (life_of("archive", True), "In the archive.", "stays: active", True),
        (life_of("trash", False, NOW_MS + 29 * DAY), "In the bin: deleted for good", "deleted in 29 d", False),
    ],
)
def test_the_swarm_tab_of_a_ledger_away_from_home_says_where_it_is(
    open_life: Callable[..., LifePage], life: dict[str, Any], rule: str, leaves: str, enabled: bool
) -> None:
    page = open_life(life)
    expect(page.tab.locator("#life-rule")).to_contain_text(rule)
    expect(page.tab.locator("#life-when")).to_have_text(leaves)
    expect(page.tab.locator("#life-active")).to_be_enabled(enabled=enabled)


def test_the_swarm_tab_reads_the_state_again_every_minute(browser: Any) -> None:
    page = LifePage(browser, life_of(leaves_at=NOW_MS + 5 * HOUR), clock=True)
    try:
        expect(page.tab.locator("#life-when")).to_have_text("archive in 5 h")
        page.life = life_of(active=True)
        page.tab.clock.run_for(60_500)
        expect(page.tab.locator("#life-when")).to_have_text("stays: active")
        assert page.errors == []
    finally:
        page.context.close()


def test_the_swarm_tab_shows_no_check_before_the_server_tells_its_state(open_life: Callable[..., LifePage]) -> None:
    expect(open_life(None).tab.locator("#swarm-life")).to_be_hidden()


def test_the_check_row_stays_inside_the_swarm_box_on_a_phone(open_life: Callable[..., LifePage]) -> None:
    page = open_life(life_of(leaves_at=NOW_MS + 5 * HOUR), 390)
    assert page.tab.evaluate("document.documentElement.scrollWidth <= innerWidth")
    row_box, box = page.box("swarm-life"), page.box("swarm-box")
    assert box["x"] <= row_box["x"] and row_box["x"] + row_box["width"] <= box["x"] + box["width"]


def life_js(expression: str) -> Any:
    source = (MODULES / "life_text.js").read_text(encoding="utf-8").replace("export function", "function")
    script = f"{source}\nconsole.log(JSON.stringify({expression}));"
    return json.loads(subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True).stdout)


def test_the_time_left_reads_in_its_largest_plain_unit() -> None:
    cases = {
        -1: "now",
        0: "now",
        1: "in 1 min",
        59 * MINUTE + 1: "in 1 h",
        59 * MINUTE: "in 59 min",
        HOUR: "in 1 h",
        8 * HOUR - MINUTE: "in 8 h",
        47 * HOUR: "in 47 h",
        48 * HOUR: "in 2 d",
        30 * DAY: "in 30 d",
    }
    assert life_js(f"{json.dumps(list(cases))}.map(within)") == list(cases.values())


def test_clearing_warns_only_once_the_time_of_a_ledger_is_over() -> None:
    values = json.dumps({"home_hours": 8, "archive_days": 7})
    home = f"[1, 8, 9].map((h) => clearWarning({{created_at: 0}}, 'home', h * {HOUR}, {values}) !== '')"
    archive = f"[1, 7, 8].map((d) => clearWarning({{archived_at: 0}}, 'archive', d * {DAY}, {values}) !== '')"
    assert life_js(home) == life_js(archive) == [False, True, True]
    unknown = life_js("['home', 'archive'].map((w) => clearWarning({created_at: 0, archived_at: 0}, w, 1, null))")
    assert all(text.startswith("Clear the Active check?") and "undefined" not in text for text in unknown)


def test_the_rules_take_their_numbers_from_the_server_and_leave_them_out_without() -> None:
    values = json.dumps({"home_hours": 3, "archive_days": 4, "paused_days": 5, "bin_days": 6})
    rules = "[...['home', 'archive', 'bin'].map((p) => lifeRule(p, V)), ...['home', 'archive', 'trash'].map((p) => swarmRule(p, V))]"
    told = life_js(rules.replace("V", values))
    for text, number in zip(told, ("3 hours", "4 days", "6 days") * 2, strict=True):
        assert number in text
    assert "5 days" in told[0] and "5 days" in told[3]
    bare = life_js(rules.replace("V", "null"))
    assert not any(character.isdigit() for text in bare for character in text)
    assert not any("undefined" in text for text in bare)


def test_the_shell_and_the_scripts_hold_no_number_of_a_rule() -> None:
    script = (MODULES / "life_text.js").read_text(encoding="utf-8")
    for text in ("8 hours", "7 days", "30 days"):
        assert text not in script
        assert text not in shell_html()
