import contextlib
import json
import re
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts" / "swarm_ledger"))

from scripts.swarm_ledger import ledger_server as server  # noqa: E402
from tests.swarm_ledger.ledger_page import chromium, rendered_home, served  # noqa: E402

URL = "/"
NOW = 700 * 60000
LONG = " ".join(["The overview runs on well past the width of its column."] * 12)
LEDGERS = {
    "a": ("swarm", 3, 1, "running", 0, 300),
    "b": ("small", 9, 0, None, 0, 500),
    "c": ("swarm", 1, 7, "stopped", 5, 100),
    "d": ("small", 0, 2, "paused", 0, 400),
    "e": ("swarm", 5, 3, "drained", 0, 200),
    "f": ("swarm", 6, 4, "stopped", 0, 50),
    "g": ("swarm", 2, 5, "stopping", 0, 600),
}
BLOCKED_STORAGE = (
    """Object.defineProperty(window, "localStorage", { get() { throw new Error("storage blocked"); } });"""
)


def summaries():
    return [
        {
            "slug": slug,
            "title": f"Ledger {slug} " + ("with a title long enough to need a second line " * 3 if slug == "a" else ""),
            "overview": LONG if slug == "a" else f"Overview {slug}",
            "size": size,
            "open": open_,
            "done": done,
            "closed_at": closed,
            "updated_at": at * 60000,
        }
        for slug, (size, open_, done, _, closed, at) in LEDGERS.items()
    ]


@contextlib.contextmanager
def listed(rows=None, states=None):
    states = states or {slug: spec[3] for slug, spec in LEDGERS.items()}
    with (
        patch.object(server, "ledger_summaries", return_value=rows or summaries()),
        patch.object(server, "bin_summaries", return_value=[{**summaries()[0], "deleted_at": 0, "days_left": 3}]),
        patch.object(server, "swarm_state", side_effect=lambda slug: states.get(slug)),
        patch.object(server.ledger_bin, "entries", return_value={}),
    ):
        yield


@pytest.fixture(scope="module")
def browser():
    with chromium() as launched:
        yield launched


@pytest.fixture(scope="module")
def home_html(browser):
    pages = {}

    def render(view="home"):
        if view not in pages:
            with listed():
                pages[view] = rendered_home(server, browser, view, NOW)
        return pages[view]

    return render


def row_attrs(page):
    return {m.group(1): m.group(0) for m in re.finditer(r'<li class="row"[^>]* data-slug="(\w)"[^>]*>', page)}


@pytest.mark.browser
def test_home_rows_carry_the_values_their_columns_sort_by(home_html):
    rows = row_attrs(home_html())
    assert set(rows) == set(LEDGERS)
    assert 'data-kind="small"' in rows["b"]
    assert 'data-open="9"' in rows["b"]
    assert 'data-done="7"' in rows["c"]
    assert f'data-at="{600 * 60000}"' in rows["g"]


@pytest.mark.parametrize(("slug", "rank"), [("a", 0), ("d", 1), ("g", 1), ("e", 2), ("f", 3), ("b", 4), ("c", 5)])
@pytest.mark.browser
def test_swarm_rank_runs_running_paused_drained_stopped_none_closed(home_html, slug, rank):
    assert f'data-swarm="{rank}"' in row_attrs(home_html())[slug]


@pytest.mark.browser
def test_unknown_swarm_state_ranks_with_no_swarm(browser):
    with listed(states={"a": "rebooting"}):
        rows = row_attrs(rendered_home(server, browser, "home", NOW))
    assert 'data-swarm="4"' in rows["a"]
    assert 'data-swarm="4"' in rows["b"]


@pytest.mark.browser
def test_exactly_kind_open_done_swarm_and_activity_headers_sort(home_html):
    page = home_html()
    assert re.findall(r'data-sort="(\w+)"', page) == ["kind", "open", "done", "swarm", "at"]
    assert 'class="fold"' not in page
    assert 'id="fold-all"' not in page


@pytest.mark.browser
def test_a_ledger_without_activity_sorts_as_oldest(browser):
    with listed(rows=[{**summaries()[0], "updated_at": None}]):
        page = rendered_home(server, browser, "home", NOW)
    assert ' data-at="0">' in page


@pytest.mark.browser
def test_a_row_title_is_escaped(browser):
    with listed(rows=[{**summaries()[1], "title": "Beta <plan><img src=x>"}]):
        page = rendered_home(server, browser, "home", NOW)
    assert "<img" not in page.split('<ul id="rows" role="rowgroup">', 1)[1]
    assert 'data-tip="Beta &lt;plan&gt;&lt;img src=x&gt;"' in page


@pytest.mark.browser
def test_bin_has_no_fold_or_sort_controls(home_html):
    page = home_html("bin")
    assert '<li class="row" role="row"><span class="title" role="cell"><a href="/a"' in page
    assert "data-sort=" not in page
    assert 'class="fold"' not in page
    assert 'id="fold-all"' not in page


@pytest.fixture
def context(browser):
    with listed(), served(server) as base:
        context = browser.new_context(viewport={"width": 1920, "height": 1080}, base_url=base)
        context.set_default_timeout(5000)
        context.add_init_script(f"Date.now = () => {NOW};")
        yield context
        context.close()


def opened_page(context):
    page = context.new_page()
    page.goto(URL)
    page.wait_for_selector("li.row")
    return page


@pytest.fixture
def tab(context):
    return opened_page(context)


def reload(tab):
    tab.reload()
    tab.wait_for_selector("li.row")


def order(tab):
    return tab.evaluate("() => [...document.querySelectorAll('li.row')].map((r) => r.dataset.slug).join('')")


def arrows(tab):
    return tab.evaluate(
        "() => Object.fromEntries([...document.querySelectorAll('.sort')].map((b) => [b.dataset.sort, b.querySelector('i').textContent]))"
    )


def heights(tab):
    return tab.evaluate("() => [...document.querySelectorAll('li.row')].map((r) => r.getBoundingClientRect().height)")


@pytest.mark.browser
def test_home_side_margins_are_192_pixels_each_on_a_wide_screen(tab):
    pads = tab.evaluate(
        "() => { const s = getComputedStyle(document.querySelector('main')); return [s.paddingLeft, s.paddingRight]; }"
    )
    assert pads == ["192px", "192px"]


@pytest.mark.browser
def test_rows_render_on_one_line_of_equal_height_with_no_fold_control(tab):
    assert len(set(heights(tab))) == 1
    assert tab.locator("#fold-all").count() == 0
    assert tab.locator("li.row .fold").count() == 0
    assert (
        tab.evaluate("() => getComputedStyle(document.querySelector('li.row[data-slug=a] .ov')).whiteSpace") == "nowrap"
    )


@pytest.mark.browser
def test_default_order_is_activity_newest_first_and_every_sortable_header_shows_an_arrow(tab):
    assert order(tab) == "gbdaecf"
    assert arrows(tab) == {"kind": "↕", "open": "↕", "done": "↕", "swarm": "↕", "at": "▼"}


@pytest.mark.browser
def test_a_header_click_sorts_by_it_and_a_second_click_reverses(tab):
    tab.locator(".sort[data-sort=done]").click()
    assert order(tab) == "cgfedab"
    assert arrows(tab)["done"] == "▼"
    assert arrows(tab)["at"] == "↕"
    tab.locator(".sort[data-sort=done]").click()
    assert order(tab) == "badefgc"
    assert arrows(tab)["done"] == "▲"


@pytest.mark.browser
def test_open_and_kind_sort(tab):
    tab.locator(".sort[data-sort=open]").click()
    assert order(tab) == "bfeagcd"
    tab.locator(".sort[data-sort=kind]").click()
    assert order(tab) == "bdgaecf"


@pytest.mark.browser
def test_swarm_sort_runs_running_paused_drained_stopped_none_closed(tab):
    tab.locator(".sort[data-sort=swarm]").click()
    assert order(tab) == "agdefbc"
    assert arrows(tab)["swarm"] == "▲"


@pytest.mark.browser
def test_the_sort_choice_is_remembered_across_reloads(tab):
    tab.locator(".sort[data-sort=swarm]").click()
    tab.locator(".sort[data-sort=swarm]").click()
    reload(tab)
    assert order(tab) == "cbfegda"
    assert arrows(tab)["swarm"] == "▼"


@pytest.mark.browser
def test_a_corrupt_stored_sort_falls_back_to_activity(context):
    context.add_init_script("""localStorage.setItem("home-sort", JSON.stringify({ key: "nope", dir: 7 }));""")
    tab = opened_page(context)
    assert order(tab) == "gbdaecf"


@pytest.mark.browser
def test_blocked_storage_still_sorts(context):
    context.add_init_script(BLOCKED_STORAGE)
    tab = opened_page(context)
    assert order(tab) == "gbdaecf"
    tab.locator(".sort[data-sort=open]").click()
    assert order(tab) == "bfeagcd"


HOME_JS = Path(server.__file__).with_name("static") / "home" / "home.js"
NODE_DOM = """
class El {
  constructor(tag) { this.tag = tag; this.attrs = {}; this.kids = []; this.textContent = ""; this.content = {}; }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  append(...kids) { this.kids.push(...kids); }
  get children() { return this.kids.filter((kid) => kid instanceof El); }
}
const document = { createElement: (tag) => new El(tag), querySelector: () => ({ className: "home" }), getElementById: () => new El("ul"), addEventListener: () => {} };
const fetch = () => new Promise(() => {});
const location = { search: "" };
const loadTips = () => null, readCollection = fetch, readLayout = fetch, openSession = fetch, writeBin = fetch;
const writeLayout = fetch, writeLedgerSwarm = fetch;
"""


def node_home_rows(rows):
    lines = HOME_JS.read_text(encoding="utf-8").removesuffix("start();\n").splitlines()
    life_text = HOME_JS.parents[1] / "js" / "life_text.js"
    lines += life_text.read_text(encoding="utf-8").replace("export function", "function").splitlines()
    source = "\n".join(line for line in lines if not line.startswith("import "))
    shown = "rows.map((s) => homeRow(s, NOW)).map((r) => ({ attrs: r.attrs, tip: r.kids[0].kids[0].attrs['data-tip'], title: r.kids[0].kids[0].textContent }))"
    script = f"{NODE_DOM}{source}\nconst NOW = {NOW}; const rows = {json.dumps(rows)};\nconsole.log(JSON.stringify({shown}));"
    return json.loads(subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True).stdout)


def test_rows_carry_the_swarm_rank_and_activity_the_sort_reads():
    states = ["running", "paused", "stopping", "drained", "stopped", None, "rebooting"]
    rows = [{**summaries()[0], "slug": f"s{n}", "swarm": state} for n, state in enumerate(states)]
    rows.append({**summaries()[0], "slug": "closed", "closed_at": 5, "swarm": "running"})
    rows.append({**summaries()[0], "slug": "quiet", "updated_at": None})
    shown = [row["attrs"] for row in node_home_rows(rows)]
    assert [row["data-swarm"] for row in shown[:-1]] == ["0", "1", "1", "2", "3", "4", "4", "5"]
    assert shown[-1]["data-at"] == "0"


def test_a_row_names_its_ledger_as_text_never_as_markup():
    [row] = node_home_rows([{**summaries()[1], "title": "Beta <plan><img src=x>"}])
    assert row["tip"] == "Beta <plan><img src=x>"
    assert row["title"] == "Beta <plan><img src=x>"
