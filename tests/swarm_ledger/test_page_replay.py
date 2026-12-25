import datetime
import json

import pytest

from tests.swarm_ledger import page_replay, page_replay_proof
from tests.swarm_ledger.test_caps_columns import browser as chromium_browser

browser = chromium_browser


import shutil
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

from playwright.sync_api import Browser, Page


@pytest.fixture
def scrolling_page(browser: Browser) -> Iterator[Page]:
    page = browser.new_page()
    try:
        page.route("http://replay.test/", lambda route: route.fulfill(body=""))
        page.goto("http://replay.test/", wait_until="domcontentloaded")
        page.set_content(
            '<button id="outside">Outside</button>'
            '<main id="main-content" style="height:200px;overflow:auto">'
            '<div id="content" style="height:6000px;padding-top:3000px">'
            '<a id="link" style="display:block">Operator notes</a><span id="hidden" style="display:none">Hidden</span>'
            "</div></main>"
        )
        yield page
    finally:
        page.close()


@pytest.mark.feature("page-equivalence-scroll-settling")
@pytest.mark.parametrize(
    ("base", "head", "expected"),
    [
        ({"first": 1, "second": 2}, {"second": 2, "first": 1}, "$: keys ['first', 'second'] != ['second', 'first']"),
        (
            {"nested": {"first": 1, "second": 2}},
            {"nested": {"second": 2, "first": 1}},
            "$.nested: keys ['first', 'second'] != ['second', 'first']",
        ),
        ({"first": 1, "second": 2}, {"first": 1, "second": 2}, None),
    ],
)
def test_first_difference_reports_reordered_object_keys(
    base: page_replay_proof.JsonValue, head: page_replay_proof.JsonValue, expected: str | None
) -> None:
    assert page_replay_proof.first_difference(base, head) == expected


@pytest.mark.feature("page-equivalence-scroll-settling")
@pytest.mark.parametrize("offsets", [(2556, 2557), (2557, 2556)])
@pytest.mark.browser
def test_capture_equates_adjacent_scroll_offsets(scrolling_page: Page, offsets: tuple[int, int]) -> None:
    captures = []
    for offset in offsets:
        scrolling_page.locator("#main-content").evaluate("(el, top) => el.scrollTop = top", offset)
        assert scrolling_page.locator("#main-content").evaluate("el => el.scrollTop") == offset
        captures.append(scrolling_page.evaluate(page_replay.CAPTURE))
    assert captures[0] == captures[1]


@pytest.mark.feature("page-equivalence-scroll-settling")
@pytest.mark.browser
def test_capture_rejects_a_one_pixel_document_shift(scrolling_page: Page) -> None:
    scrolling_page.locator("#main-content").evaluate("el => el.scrollTop = 2556")
    before = scrolling_page.evaluate(page_replay.CAPTURE)
    scrolling_page.add_style_tag(content="#link { display: block; transform: translateY(1px); }")
    shifted = scrolling_page.evaluate(page_replay.CAPTURE)
    assert before["html"] == shifted["html"]
    assert before != shifted
    previous = next(box for box in before["boxes"] if box[0] == "link")
    planted = next(box for box in shifted["boxes"] if box[0] == "link")
    assert planted[2] == previous[2] + 1


@pytest.mark.feature("page-equivalence-isolated-grader-helper")
def test_isolated_replay_loads_the_helper_from_its_grader_checkout(tmp_path: Path) -> None:
    grader = tmp_path / "grader"
    folder = grader / "tests" / "swarm_ledger"
    folder.mkdir(parents=True)
    (grader / "tests" / "__init__.py").write_text("")
    (folder / "__init__.py").write_text("")
    helper = folder / "ledger_page.py"
    helper.write_text("view_page = __file__\n")
    replay = folder / "page_replay.py"
    source_path = Path(page_replay.__file__)
    source = source_path.read_text()
    shutil.copy2(source_path.with_name("page_replay.json"), folder / "page_replay.json")
    tested = tmp_path / "head"
    tested.mkdir()
    code = "import runpy, sys; print(runpy.run_path(sys.argv[1])['view_page'])"
    command = [sys.executable, "-I", "-S", "-c", code, str(replay)]
    needle = "sys.path.insert(0, str(Path(__file__).resolve().parents[2]))\n"
    replay.write_text(source.replace(needle, ""))
    broken = subprocess.run(command, cwd=tested, capture_output=True, text=True, timeout=15)
    print(f"original isolated import: {broken.returncode}; {broken.stderr}")
    assert broken.returncode != 0
    assert "No module named 'tests'" in broken.stderr
    replay.write_text(source)
    fixed = subprocess.run(command, cwd=tested, capture_output=True, text=True, timeout=15)
    print(f"corrected isolated import: {fixed.returncode}; {fixed.stdout}")
    assert fixed.returncode == 0, fixed.stderr
    assert fixed.stdout.strip() == str(helper)


class LateOutline:
    def __init__(self):
        self.delivered = False
        self.polls = 0

    def evaluate(self, script):
        if script == page_replay.FLUSH:
            self.polls = 0
            return None
        if script == page_replay.FLUSHED:
            self.polls += 1
            self.delivered = self.delivered or self.polls == 2
            return self.polls >= 2
        return [0, "outline marked" if self.delivered else "outline pending"]

    def wait_for_function(self, script, **kwargs):
        while not self.evaluate(script):
            pass


class StalledOutline:
    def __init__(self):
        self.captures = 0

    def evaluate(self, script):
        if script == page_replay.FLUSHED:
            return False
        if script != page_replay.FLUSH:
            self.captures += 1
        return None

    def wait_for_function(self, script, **kwargs):
        raise TimeoutError("observer delivery did not complete")


@pytest.mark.browser
def test_quiet_drains_a_real_observer_delivery_under_the_paused_clock(browser):
    page = browser.new_page()
    try:
        page.clock.install(time=page_replay.START - datetime.timedelta(seconds=10))
        page.clock.pause_at(page_replay.START)
        page.route(
            "http://replay.test/",
            lambda route: route.fulfill(
                content_type="text/html",
                body='<main id="main-content"><a id="link">Operator notes</a></main><script>window.__inflight = 0;'
                'new IntersectionObserver(() => { document.getElementById("link").className = "on"; })'
                '.observe(document.getElementById("link"));</script>',
            ),
        )
        page.goto("http://replay.test/")
        now = page_replay.quiet(page)
    finally:
        page.close()
    assert '<a id="link" class="on">' in json.loads(now[1])["html"]


@pytest.mark.browser
def test_capture_ignores_empty_outline_class_but_preserves_real_page_changes(browser):
    page = browser.new_page()
    try:
        page.route("http://replay.test/", lambda route: route.fulfill(body=""))
        page.goto("http://replay.test/", wait_until="domcontentloaded")
        page.set_content('<main id="main-content"><a id="link">Operator notes</a></main>')
        absent = page.evaluate(page_replay.CAPTURE)
        page.locator("#link").evaluate('(link) => link.className = ""')
        empty = page.evaluate(page_replay.CAPTURE)
        assert empty == absent
        assert page.locator("#link").get_attribute("class") == ""
        page.locator("#link").evaluate('(link) => link.className = "on"')
        assert page.evaluate(page_replay.CAPTURE) != absent
        page.locator("#link").evaluate(
            '(link) => { link.removeAttribute("class"); link.textContent = "Changed notes"; }'
        )
        assert page.evaluate(page_replay.CAPTURE) != absent
    finally:
        page.close()


def test_quiet_waits_for_pending_outline_deliveries_before_capture():
    assert page_replay.quiet(LateOutline()) == [0, "outline marked"]


def test_quiet_uses_readiness_instead_of_fixed_sleeps(monkeypatch):
    def fixed_sleep(seconds):
        pytest.fail("page readiness must not depend on a fixed sleep")

    monkeypatch.setattr(page_replay.time, "sleep", fixed_sleep)
    assert page_replay.quiet(LateOutline()) == [0, "outline marked"]


def test_quiet_times_out_instead_of_capturing_while_a_delivery_stays_pending(monkeypatch):
    monkeypatch.setattr(page_replay.time, "sleep", lambda seconds: None)
    page = StalledOutline()
    with pytest.raises(TimeoutError):
        page_replay.quiet(page)
    assert page.captures == 0


def _step(stamp: int, text: str = "Started t1", fixture: int = 1791294000000, html: str = "<main></main>") -> dict:
    """One recorded replay step whose storage holds page clock stamps written at stamp."""
    doc = {"chat": [{"at": fixture, "text": "Will do"}, {"at": stamp, "text": text}]}
    return {
        "step": "chat",
        "page": {
            "html": html,
            "storage": {
                "plan-ledger:replay:v2": json.dumps({"doc": doc, "at": stamp}),
                "plan-ledger:replay:v2:pending": json.dumps({"ops": [], "checks": {}, "at": stamp}),
                "plan-ledger:replay:chat-seen": str(stamp),
                "plan-ledger:replay:fold": '{"notes-box":true}',
            },
        },
        "requests": [],
    }


def test_unclocked_equates_replays_that_differ_only_in_page_clock_stamps() -> None:
    base = page_replay.unclocked([_step(1791300604360)])
    head = page_replay.unclocked([_step(1791300604340)])
    assert json.dumps(base) == json.dumps(head)
    storage = base[0]["page"]["storage"]
    assert page_replay.CLOCK_STAMP in storage["plan-ledger:replay:chat-seen"]
    assert '"at":1791294000000' in storage["plan-ledger:replay:v2"]


@pytest.mark.parametrize(
    "fault",
    [
        _step(1791300604340, text="Started t2"),
        _step(1791300604340, fixture=1791294000001),
        _step(1791300604340, html="<main>changed</main>"),
    ],
)
def test_unclocked_still_reports_a_real_page_difference(fault: dict[str, object]) -> None:
    base = page_replay.unclocked([_step(1791300604360)])
    head = page_replay.unclocked([fault])
    assert json.dumps(base) != json.dumps(head)
