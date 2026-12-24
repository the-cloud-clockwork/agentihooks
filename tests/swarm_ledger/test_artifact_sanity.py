import json
import shutil
import sys
from collections import Counter
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.swarm_ledger import artifact_sanity as sanity
from tests.swarm_ledger.test_artifacts import SVG
from tests.swarm_ledger.test_caps_columns import browser as chromium_browser

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "artifacts"
AUDIT = FIXTURES / "impeccable-audit-summary.md"
DELIVERY = FIXTURES / "realtime-delivery-findings.md"
NARROW = ".art-doc { max-width: 90ch; overflow-wrap: anywhere; }"
WIDE = ".art-doc { max-width: 180ch; margin: 0 auto; line-height: 1.6; overflow-wrap: break-word; }"
browser = chromium_browser


def page_folder(root: Path) -> Path:
    """A copy of the ledger page shell and every static asset, as a head checkout would carry them."""
    own = sanity.SHELL.parent
    shutil.copytree(own / "static", root / "static")
    for name in ("shell.html", "palette.css", "tooltips.js"):
        shutil.copy(own / name, root / name)
    return root


def good_markdown(**changes):
    measure = {
        "kind": "markdown",
        "page_overflow": False,
        "body_overflow": False,
        "close_visible": True,
        "json_nodes": 0,
        "ch": 8.0,
        "width": 1440.0,
        "font_px": 13.0,
        "page_font_px": 13.0,
        "counts": {"h": 2, "li": 3, "table": 1, "pre": 1},
        "boxes_inside": True,
        "clipped": [],
        "broken_tokens": [],
        "tiny_cells": [],
    }
    return {**measure, **changes}


EXPECTED = Counter(h=2, li=3, table=1, pre=1)


class TestExpectedBlocks:
    def test_counts_the_real_audit_summary(self):
        assert sanity.expected_blocks(AUDIT.read_text()) == Counter(h=5, li=4, table=1, pre=0)

    def test_counts_the_real_delivery_report(self):
        assert sanity.expected_blocks(DELIVERY.read_text()) == Counter(h=14, li=25, table=4, pre=1)

    def test_fenced_lines_are_code_not_headings_or_lists(self):
        text = "# Title\n\n~~~\n# not a heading\n- not a list\n~~~\n\n1. one\n2) two\n+ three\n"
        assert sanity.expected_blocks(text) == Counter(h=1, li=3, table=0, pre=1)

    def test_an_unclosed_fence_runs_to_the_end(self):
        assert sanity.expected_blocks("```\n# a\n| x | y |\n|---|---|\n") == Counter(h=0, li=0, table=0, pre=1)

    def test_table_rows_end_at_the_first_line_without_a_pipe(self):
        text = "| a | b |\n| --- | --- |\n| 1 | 2 |\n- after\n\n| c |\n|:---|\n"
        assert sanity.expected_blocks(text) == Counter(h=0, li=1, table=2, pre=0)

    def test_a_pipe_line_without_a_rule_is_a_paragraph(self):
        assert sanity.expected_blocks("a | b\nc | d\n# h\n") == Counter(h=1, li=0, table=0, pre=0)

    def test_quotes_count_their_inner_blocks(self):
        text = "> ## Quoted\n> - one\n>- two\nplain\n"
        assert sanity.expected_blocks(text) == Counter(h=1, li=2, table=0, pre=0)

    def test_rules_blank_lines_and_paragraphs_add_nothing(self):
        text = "para one\ncontinues\n\n***\n___\n\r\nlast\r\n# end\r# again"
        assert sanity.expected_blocks(text) == Counter(h=2, li=0, table=0, pre=0)

    def test_a_list_after_a_paragraph_line_starts_a_list(self):
        assert sanity.expected_blocks("intro\n- a\n- b\n") == Counter(h=0, li=2, table=0, pre=0)

    def test_a_heading_needs_a_space_after_its_marks(self):
        assert sanity.expected_blocks("#tag\n####### seven\n###### six\n") == Counter(h=1, li=0, table=0, pre=0)

    def test_each_fence_counts_once_and_its_body_is_skipped_line_by_line(self):
        text = "```\none\n```\n# after\n~~~\n~~~\n# again"
        assert sanity.expected_blocks(text) == Counter(h=2, pre=2)

    def test_a_header_only_table_hands_the_next_line_back(self):
        assert sanity.expected_blocks("| a |\n|---|\n# h") == Counter(h=1, table=1)

    def test_a_table_and_a_pipe_line_may_end_the_text(self):
        assert sanity.expected_blocks("| a |\n|---|") == Counter(table=1)
        assert sanity.expected_blocks("# h\nx | y") == Counter(h=1)

    def test_table_body_rows_are_never_read_as_a_new_table(self):
        assert sanity.expected_blocks("| a |\n|---|\n| b |\n|---|\n") == Counter(table=1)
        assert sanity.expected_blocks("| a |\n|---|\n|---|\nend") == Counter(table=1)

    def test_a_paragraph_swallows_pipe_lines_that_follow_it(self):
        assert sanity.expected_blocks("intro\n| a |\n|---|\n") == Counter()

    def test_carriage_returns_split_lines(self):
        assert sanity.expected_blocks("| a |\r\n|---|\r\n| 1 |\r# h") == Counter(h=1, table=1)


class TestCheck:
    def test_a_wide_well_formed_markdown_view_passes(self):
        assert sanity.check(good_markdown(), EXPECTED) == []

    def test_width_must_double_the_ninety_ch_baseline(self):
        assert sanity.check(good_markdown(width=1439.0), EXPECTED) == []
        assert sanity.check(good_markdown(width=1438.9), EXPECTED) == [
            "reading width 1439px is under 2 x 90ch (1440px)"
        ]

    def test_the_old_ninety_ch_column_fails(self):
        assert sanity.check(good_markdown(width=720.0), EXPECTED) == ["reading width 720px is under 2 x 90ch (1440px)"]

    def test_font_size_must_match_the_page(self):
        assert sanity.check(good_markdown(font_px=11.0), EXPECTED) == ["font size 11.0px differs from the page 13.0px"]

    def test_block_counts_must_match_the_source(self):
        failures = sanity.check(good_markdown(counts={"h": 1, "li": 3, "table": 0, "pre": 2}), EXPECTED)
        assert failures == [
            "h rendered 1, source has 2",
            "table rendered 0, source has 1",
            "pre rendered 2, source has 1",
        ]

    def test_markdown_without_expected_counts_compares_with_zero(self):
        assert sanity.check(good_markdown(counts={"h": 0, "li": 0, "table": 0, "pre": 0})) == []

    def test_overflow_and_clipping_fail(self):
        measure = good_markdown(
            page_overflow=True, body_overflow=True, close_visible=False, boxes_inside=False, clipped=["td", "pre", "td"]
        )
        assert sanity.check(measure, EXPECTED) == [
            "the page scrolls sideways",
            "the viewer body scrolls sideways",
            "the viewer close control is clipped",
            "a table or code block reaches past the viewer",
            "clipped text in pre, td",
        ]

    def test_broken_words_and_tiny_cells_fail(self):
        measure = good_markdown(broken_tokens=["`inbox_channel.py`", "`rewake.py`"], tiny_cells=["Async rewake hook"])
        assert sanity.check(measure, EXPECTED) == [
            "2 words broken mid word, first `inbox_channel.py`",
            "1 table cells under 8ch, first Async rewake hook",
        ]

    def test_json_needs_nested_blocks(self):
        base = {"page_overflow": False, "body_overflow": False, "close_visible": True}
        assert sanity.check({**base, "kind": "json", "json_nodes": 3}) == []
        assert sanity.check({**base, "kind": "json", "json_nodes": 0}) == ["the JSON viewer shows no nested blocks"]

    def test_images_must_load_inside_the_viewer(self):
        base = {"page_overflow": False, "body_overflow": False, "close_visible": True, "kind": "image"}
        assert sanity.check({**base, "image": {"loaded": True, "inside": True}}) == []
        failed = ["the image did not load inside the viewer"]
        assert sanity.check({**base, "image": {"loaded": False, "inside": True}}) == failed
        assert sanity.check({**base, "image": {"loaded": True, "inside": False}}) == failed

    def test_an_empty_viewer_fails(self):
        measure = {"page_overflow": False, "body_overflow": False, "close_visible": True, "kind": "none"}
        assert sanity.check(measure) == ["the viewer rendered nothing"]


class TestPage:
    def test_each_file_is_listed_by_name_and_type_on_an_unreachable_port(self, tmp_path):
        svg = tmp_path / "flow.svg"
        svg.write_bytes(SVG)
        doc = sanity.ledger_doc([AUDIT, svg])
        rows = '[{"id": "art-0", "title": "impeccable-audit-summary.md", "file": {"id": "impeccable-audit-summary.md", '
        assert (
            json.dumps(doc["artifacts"])
            == rows
            + '"type": "text/markdown"}}, {"id": "art-1", "title": "flow.svg", "file": {"id": "flow.svg", "type": "image/svg+xml"}}]'
        )
        assert doc["title"] == "Artifact sanity"
        html = sanity.page_html()
        assert '<meta name="ledger-port" content="9">' in html
        assert "__LEDGER_" not in html
        assert '<link rel="stylesheet" href="/static/000000000000/palette.css">' in html
        assert "--canvas" in sanity.assets()["palette.css"].read_text()


@pytest.fixture
def fixture_files():
    return sorted(FIXTURES.iterdir())


@pytest.fixture
def narrow(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    served = sanity.assets()
    styles = tmp_path / "ledger.css"
    source = served["css/ledger.css"].read_text()
    assert WIDE in source
    styles.write_text(source.replace(WIDE, NARROW))
    monkeypatch.setattr(sanity, "assets", lambda pages=None: {**served, "css/ledger.css": styles})


@pytest.mark.browser
def test_real_artifacts_render_wide_and_readable_in_the_viewer(browser, fixture_files):
    report = sanity.run(browser, fixture_files)
    assert report == {path.name: [] for path in fixture_files}


@pytest.mark.browser
def test_an_artifact_named_inside_another_name_opens_its_own_viewer(browser, tmp_path):
    files = [tmp_path / "notes.md", tmp_path / "old-notes.md"]
    files[0].write_text("# Notes\n")
    files[1].write_text("- old\n")
    assert sanity.run(browser, files) == {"notes.md": [], "old-notes.md": []}


@pytest.mark.browser
def test_the_old_narrow_column_fails_width_and_compacts_the_delivery_table(browser, fixture_files, narrow):
    report = sanity.run(browser, fixture_files)
    for name in (AUDIT.name, DELIVERY.name):
        assert any(f.startswith("reading width") for f in report[name]), report[name]
    assert any("broken mid word" in f for f in report[DELIVERY.name]), report[DELIVERY.name]
    assert report["handoff-proposal.json"] == [] and report["handoff-flow.svg"] == []


class FakeRoute:
    def __init__(self, url=""):
        self.request = SimpleNamespace(url=url)
        self.answer = None

    def fulfill(self, **answer):
        self.answer = answer


class FakeTab:
    def __init__(self):
        self.routes, self.visited, self.waited, self.closed = {}, [], [], False

    def route(self, pattern, handler):
        self.routes[pattern] = handler

    def goto(self, url):
        self.visited.append(url)

    def wait_for_function(self, script):
        self.waited.append(script)

    def close(self):
        self.closed = True


class FakeBrowser:
    def new_page(self, viewport):
        self.viewport, self.tab = viewport, FakeTab()
        return self.tab


def answered(handler: Any, url: str = "") -> Any:
    route = FakeRoute(url)
    handler(route)
    return route.answer


def test_the_harness_serves_each_asset_with_its_type_and_refuses_an_unknown_one():
    served = sanity.assets()
    base = "http://127.0.0.1:9/static/000000000000/"
    css, js = served["css/ledger.css"], served["js/main.js"]
    assert answered(lambda r: sanity._asset(r, served), base + "css/ledger.css") == {
        "body": css.read_text(),
        "content_type": "text/css; charset=utf-8",
    }
    assert answered(lambda r: sanity._asset(r, served), base + "js/main.js") == {
        "body": js.read_text(),
        "content_type": "text/javascript; charset=utf-8",
    }
    assert answered(lambda r: sanity._asset(r, served), base + "js/missing.js") == {
        "status": 404,
        "body": "no such asset",
    }


def test_the_harness_streams_the_ledger_revision_as_an_open_frame():
    assert answered(lambda r: sanity._events(r, {"_meta": {"rev": 1}})) == {
        "body": 'id: c0\nevent: open\ndata: {"rev": 1, "swarm": null}\n\n',
        "content_type": "text/event-stream",
    }


def test_the_harness_answers_the_summary_and_an_open_page_from_the_sanity_doc():
    doc = sanity.ledger_doc([])
    summary = answered(lambda r: sanity._summary(r, doc))["json"]
    assert summary["data"]["title"] == "Artifact sanity"
    assert summary["data"]["sections"]["tasks"] == {"open": 0, "states": {}}
    page = answered(lambda r: sanity._open_page(r, doc), "http://x/api/v1/ledgers/artifact-sanity/tasks?state=open")
    assert page["json"] == {"data": [], "revision": "r", "total": 0, "next_offset": None}


def test_the_harness_shell_fills_every_placeholder_with_the_sanity_values():
    page = sanity.page_html()
    for meta in (
        'ledger-page" content="000000000000"',
        'ledger-slug" content="artifact-sanity"',
    ):
        assert f'<meta name="{meta}>' in page
    assert "<title>Artifact sanity</title>" in page
    assert sanity.ledger_doc([])["_meta"] == {"rev": 1}


def test_the_harness_puts_its_folder_on_the_import_path_once(monkeypatch):
    folder = str(sanity.SHELL.parent)
    monkeypatch.setattr(sys, "path", [p for p in sys.path if p != folder])
    sanity.assets()
    sanity.assets()
    assert sys.path[0] == folder
    assert sys.path.count(folder) == 1


def test_the_harness_routes_the_page_its_assets_and_its_stream_then_closes_the_tab():
    browser = FakeBrowser()
    assert sanity.run(browser, []) == {}
    tab = browser.tab
    assert browser.viewport == sanity.VIEWPORT
    assert tab.visited == [sanity.PAGE_URL]
    assert tab.waited == [
        """async () => {
          const main = document.querySelector("script[type=module][src$='/js/main.js']").src;
          await (await import(new URL("sync.js", main))).loaded;
          return true;
        }"""
    ]
    assert tab.closed
    assert list(tab.routes)[-1] == "**/artifacts/**"
    assert answered(tab.routes[sanity.PAGE_URL]) == {
        "body": sanity.page_html(),
        "content_type": "text/html; charset=utf-8",
    }
    css = "http://127.0.0.1:9/static/000000000000/css/home.css"
    assert answered(tab.routes["**/static/*/**"], css)["body"] == sanity.assets()["css/home.css"].read_text()
    events_url = "http://127.0.0.1:9/api/v1/ledgers/artifact-sanity/events"
    opened = answered(tab.routes["**/api/v1/ledgers/**"], events_url)["body"]
    assert json.loads(opened.split("data: ", 1)[1]) == {"rev": 1, "swarm": None}
    summary_url = "http://127.0.0.1:9/api/v1/ledgers/artifact-sanity/summary"
    summary = answered(tab.routes["**/api/v1/ledgers/**"], summary_url)["json"]
    assert summary["data"]["title"] == "Artifact sanity"


def test_the_pages_option_reads_the_shell_and_every_asset_from_the_given_folder(tmp_path: Path) -> None:
    pages = page_folder(tmp_path)
    (pages / "shell.html").write_text("<title>__LEDGER_TITLE__ on __LEDGER_PORT__</title>")
    (pages / "static" / "js" / "head-only.js").write_text("export {};")
    assert sanity.page_html(pages) == "<title>Artifact sanity on 9</title>"
    served = sanity.assets(pages)
    assert served["js/head-only.js"] == pages / "static" / "js" / "head-only.js"
    assert served["palette.css"] == pages / "palette.css"
    assert all(path.is_relative_to(pages) for path in served.values())


def test_the_harness_serves_the_page_and_assets_of_the_given_folder(tmp_path: Path) -> None:
    pages = page_folder(tmp_path)
    (pages / "shell.html").write_text("head shell __LEDGER_SLUG__")
    (pages / "static" / "css" / "home.css").write_text("head styles")
    browser = FakeBrowser()
    assert sanity.run(browser, [], pages) == {}
    assert answered(browser.tab.routes[sanity.PAGE_URL]) == {
        "body": "head shell artifact-sanity",
        "content_type": "text/html; charset=utf-8",
    }
    css = "http://127.0.0.1:9/static/000000000000/css/home.css"
    assert answered(browser.tab.routes["**/static/*/**"], css) == {
        "body": "head styles",
        "content_type": "text/css; charset=utf-8",
    }


@pytest.mark.feature("ledger-summary-read")
def test_feed_answers_404_for_a_path_it_does_not_recognize() -> None:
    doc: dict[str, Any] = {"_meta": {"rev": 1}}
    url = "http://x/api/v1/ledgers/artifact-sanity/unknown"
    assert answered(lambda r: sanity._feed(r, doc), url) == {"status": 404, "body": "no such route"}


@pytest.mark.feature("ledger-summary-read")
@pytest.mark.parametrize("suffix", ["/swarm"])
def test_feed_routes_a_path_naming_swarm_in_the_middle_to_the_swarm_route(suffix: str) -> None:
    doc: dict[str, Any] = {"_meta": {"rev": 1}}
    url = f"http://x/api/v1/ledgers/artifact-sanity{suffix}"
    assert answered(lambda r: sanity._feed(r, doc), url) == {"json": {"data": {}, "collections": []}}


@pytest.mark.feature("ledger-summary-read")
def test_feed_answers_a_named_swarm_part_as_missing() -> None:
    doc: dict[str, Any] = {"_meta": {"rev": 1}}
    url = "http://x/api/v1/ledgers/artifact-sanity/swarm/agents?limit=100"
    assert answered(lambda r: sanity._feed(r, doc), url) == {"status": 404, "body": "no swarm"}


@pytest.mark.feature("ledger-summary-read")
def test_feed_answers_a_named_list_section_from_the_full_document() -> None:
    doc: dict[str, Any] = {"_meta": {"rev": 1}, "artifacts": [{"id": "a1"}]}
    url = "http://x/api/v1/ledgers/artifact-sanity/sections/artifacts?offset=0&limit=100"
    assert answered(lambda r: sanity._feed(r, doc), url) == {
        "json": {"data": [{"id": "a1"}], "revision": "r", "total": 1, "next_offset": None}
    }


@pytest.mark.feature("ledger-summary-read")
def test_feed_answers_the_meta_section_without_list_marks_or_phase_status_parts() -> None:
    doc: dict[str, Any] = {
        "_meta": {"rev": 1},
        "title": "Sanity",
        "notes": [{"id": "n1"}],
        "marks": {"frozen": []},
        "phase_status": {"p1": "open"},
    }
    url = "http://x/api/v1/ledgers/artifact-sanity/sections/meta"
    data = answered(lambda r: sanity._feed(r, doc), url)["json"]["data"]
    assert data["title"] == "Sanity"
    assert not {"notes", "marks", "phase_status"} & data.keys()


@pytest.mark.feature("ledger-summary-read")
@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("plans", {"data": [], "revision": "r", "total": 0, "next_offset": None}),
        ("marks", {"data": {}, "revision": "r"}),
    ],
)
def test_feed_answers_an_absent_section_with_the_empty_value_of_its_kind(name: str, expected: dict[str, Any]) -> None:
    doc: dict[str, Any] = {"_meta": {"rev": 1}}
    url = f"http://x/api/v1/ledgers/artifact-sanity/sections/{name}"
    assert answered(lambda r: sanity._feed(r, doc), url) == {"json": expected}


@pytest.mark.feature("ledger-summary-read")
def test_swarm_route_answers_the_empty_data_and_collections_body() -> None:
    assert answered(lambda r: sanity._swarm(r)) == {"json": {"data": {}, "collections": []}}


@pytest.mark.feature("ledger-summary-read")
def test_open_page_names_the_section_from_the_last_path_segment_and_numbers_its_rows() -> None:
    doc: dict[str, Any] = {"artifacts": [{"id": "a1"}, {"id": "a2"}]}
    url = "http://x/api/v1/ledgers/artifact-sanity/artifacts?state=open"
    assert answered(lambda r: sanity._open_page(r, doc), url) == {
        "json": {
            "data": [{"id": "a1", "position": 0}, {"id": "a2", "position": 1}],
            "revision": "r",
            "total": 2,
            "next_offset": None,
        }
    }


@pytest.mark.feature("ledger-summary-read")
def test_summary_reads_each_paged_section_by_its_own_name_and_answers_revision_r() -> None:
    doc: dict[str, Any] = {
        "title": "x",
        "tasks": [{"id": "t1", "state": "blocked"}],
        "slices": [{"id": "s1"}],
        "_meta": {"rev": 1},
    }
    assert answered(lambda r: sanity._summary(r, doc))["json"] == {
        "data": {
            "title": "x",
            "_meta": {"rev": 1},
            "sections": {
                "tasks": {"open": 1, "states": {"blocked": 1}},
                "phases": {"open": 0, "states": {}},
                "followups": {"open": 0, "states": {}},
                "alerts": {"open": 0, "states": {}},
                "notifications": {"open": 0, "states": {}},
                "slices": {"open": 1, "states": {"open": 1}},
                "freezes": {"open": 0, "states": {}},
                "artifacts": {"open": 0, "states": {}},
                "plans": {"open": 0, "states": {}},
            },
        },
        "revision": "r",
    }
