from collections import Counter
from collections.abc import Iterator
from dataclasses import asdict
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest

from scripts.swarm.execution import PROJECTION_OMITTED
from scripts.swarm.store import AgentRecord
from tests.swarm_ledger.ledger_page import PAGE_URL, ledger_state, serve_modules, served_ledger, shell_html, summary_of
from tests.swarm_ledger.test_caps_columns import browser as chromium_browser

browser = chromium_browser
LISTS = ("priorities", "questions", "notes", "chat", "artifacts", "artifact_trash", "sources")
OBJECTS = ("phase_status", "meta")
OPEN = ("tasks", "phases", "followups", "alerts", "slices", "freezes", "notifications", "plans")
DOC = {
    "title": "Independent sections",
    "overview": "Working sections stay available",
    "sources": ["Source readable"],
    "phases": [{"id": "p1", "title": "Phase readable", "done": False}],
    "tasks": [{"id": "t1", "title": "Task readable", "phase": "p1", "state": "open"}],
    "questions": [{"id": "q1", "text": "Question readable", "answers": []}],
    "notes": [{"id": "n1", "by": "operator", "at": 1, "text": "Note readable"}],
    "followups": [{"id": "f1", "text": "Followup readable", "done": False}],
    "priorities": [{"id": "r1", "item": "tasks/t1", "text": "Priority readable"}],
    "chat": [{"id": "c1", "by": "master", "at": 1, "text": "Chat readable"}],
}
SWARM = {
    "config": {"state": "running", "name": "Independent swarm", "max_eng": 3, "max_ci": 1},
    "tasks": {},
    "quota": {"rows": []},
    "doctor": {},
    "agents": [{"name": "engineer readable", "lane": "eng", "status": "working", "profile": "frontend"}],
    "findings": [],
    "handoffs": [],
    "overlays_available": [],
}
COLLECTIONS = ("agents", "findings", "handoffs", "overlays_available")
RETIRED = AgentRecord(
    name="engineer retired", lane="eng", task="t1", state="finished", profile="frontend", execution_id="e1"
)
HISTORY = [
    {
        **{key: value for key, value in asdict(RETIRED).items() if key not in PROJECTION_OMITTED},
        **{key: getattr(RETIRED, key) for key in ("execution_id", "hive", "runtime_backend")},
        "ended_at": 2,
        "reason": "finished",
    }
]
HIVES = [
    {
        "id": "desk",
        "name": "hive readable",
        "live": True,
        "ui": "no",
        "ephemeral": "no",
        "excluded": [],
        "cap": 5,
        "max_agents": 5,
        "agents": 2,
        "master": None,
    }
]
QUOTA = {"rows": [{"account": "account readable", "agent": "claude", "sessions": 2, "cap": 4}]}
READS = [*(f"sections/{name}" for name in (*LISTS, *OBJECTS)), *OPEN]
SWARM_READS = [f"swarm/{name}" for name in SWARM]
VISIBLE = {
    "sources": "Source readable",
    "phases": "Phase readable",
    "tasks": "Task readable",
    "questions": "Question readable",
    "notes": "Note readable",
    "followups": "Followup readable",
    "priorities": "Priority readable",
}
SWARM_SETTLED = """async () => {
  const main = document.querySelector('script[type="module"]').src;
  const reads = await import(new URL("read_state.js", main));
  return reads.readNames("swarm/").every((name) => !reads.readPending(name));
}"""


@pytest.fixture
def section_page(browser: Any) -> Iterator[tuple[Any, dict[str, Any]]]:
    page = browser.new_page(viewport={"width": 1920, "height": 1080})
    state: dict[str, Any] = {"failed": set(), "calls": Counter()}
    view = served_ledger(ledger_state(DOC))
    state["view"] = view

    def answer(route: Any) -> None:
        summary = summary_of(view)
        parts = urlsplit(route.request.url)
        resource = parts.path.split("/ledgers/", 1)[-1].partition("/")[2]
        state["calls"][resource] += 1
        if resource in state["failed"]:
            return route.fulfill(status=503, json={"error": {"message": "Unreadable"}})
        if resource == "events":
            return route.fulfill(body="event: heartbeat\ndata: {}\n\n", content_type="text/event-stream")
        if resource == "api/v1/hives":
            return route.fulfill(json={"data": HIVES, "revision": "r"})
        if resource == "summary":
            return route.fulfill(json={"data": summary, "revision": "r"})
        if resource.startswith("sections/"):
            name = resource.split("/")[1]
            data = (
                {key: value for key, value in summary.items() if key not in (*LISTS, "marks", "phase_status")}
                if name == "meta"
                else view.get(name, [] if name in LISTS else {})
            )
            return route.fulfill(json={"data": data, "revision": "r", "total": len(data), "next_offset": None})
        if resource == "swarm":
            return route.fulfill(
                json={
                    "data": {key: value for key, value in SWARM.items() if key not in COLLECTIONS},
                    "parts": [key for key in SWARM if key not in COLLECTIONS],
                    "collections": [*COLLECTIONS, "history"],
                    "revision": "r",
                }
            )
        if resource == "swarm/history":
            return route.fulfill(json={"data": HISTORY, "revision": "r", "next_cursor": None})
        if resource.startswith("swarm/") and resource.split("/")[1] in SWARM:
            return route.fulfill(json={"data": SWARM[resource.split("/")[1]], "revision": "r", "next_cursor": None})
        if resource.startswith("swarm/"):
            return route.fulfill(status=404, json={"error": {"code": "resource_missing"}})
        if resource in OPEN:
            query = parse_qs(parts.query)
            offset = int(query.get("offset", [0])[0])
            limit = int(query.get("limit", [100])[0])
            rows = view.get(resource, [])[offset : offset + limit]
            return route.fulfill(
                json={
                    "data": [{**row, "position": at + offset} for at, row in enumerate(rows)],
                    "total": len(view.get(resource, [])),
                    "revision": "r",
                    "next_offset": None,
                }
            )
        return route.fulfill(json={"data": {}, "expires_in": 3600})

    serve_modules(page)
    page.route("**/api/**", answer)
    page.route(PAGE_URL, lambda route: route.fulfill(body=shell_html(), content_type="text/html"))
    yield page, state
    page.close()


def readable_siblings(page: Any, failed: str = "") -> None:
    page.evaluate("() => { for (const box of document.querySelectorAll('.col details.fold')) box.open = true; }")
    for name, text in VISIBLE.items():
        if name != failed:
            page.wait_for_function(
                "([id, text]) => document.getElementById(id).textContent.includes(text)",
                arg=[name, text],
                timeout=15000,
            )


@pytest.mark.feature("ledger-page-bounded-section-loads")
@pytest.mark.browser
def test_successful_reads_keep_every_ledger_section_available(section_page: tuple[Any, dict[str, Any]]) -> None:
    page, _ = section_page
    page.goto(PAGE_URL)
    readable_siblings(page)
    assert page.locator("#title").text_content() == DOC["title"]
    assert page.locator("#overview").text_content() == DOC["overview"]


@pytest.mark.feature("ledger-page-bounded-section-loads")
@pytest.mark.browser
def test_the_page_reads_named_parts_and_never_the_whole_summary_or_swarm(
    section_page: tuple[Any, dict[str, Any]],
) -> None:
    page, state = section_page
    page.goto(PAGE_URL)
    readable_siblings(page)
    page.locator("#tab-swarm").click()
    page.wait_for_function(
        "() => document.querySelector('#swarm-agents').textContent.includes('engineer readable')", timeout=15000
    )
    assert set(READS) | set(SWARM_READS) <= state["calls"].keys()
    assert state["calls"]["summary"] == 0
    assert state["calls"]["swarm"] == 0


@pytest.mark.feature("ledger-page-no-history-requests")
@pytest.mark.browser
def test_a_settled_swarm_page_load_never_requests_history(section_page: tuple[Any, dict[str, Any]]) -> None:
    page, state = section_page
    page.goto(PAGE_URL)
    readable_siblings(page)
    page.locator("#tab-swarm").click()
    page.wait_for_function(
        "() => document.querySelector('#swarm-agents').textContent.includes('engineer readable')", timeout=15000
    )
    page.wait_for_function(SWARM_SETTLED, timeout=15000)
    assert state["calls"]["swarm/history"] == 0
    assert {name: state["calls"][name] for name in SWARM_READS} == dict.fromkeys(SWARM_READS, 1)


@pytest.mark.feature("ledger-page-bounded-section-loads")
@pytest.mark.parametrize("resource", READS)
@pytest.mark.browser
def test_one_failed_read_leaves_every_other_section_shown(
    section_page: tuple[Any, dict[str, Any]], resource: str
) -> None:
    page, state = section_page
    state["failed"].add(resource)
    page.goto(PAGE_URL)
    name = resource.rsplit("/", 1)[-1]
    readable_siblings(page, name)
    page.wait_for_selector(f'[data-read-error="{name}"]', state="attached", timeout=15000)
    notices = page.locator(f'[data-read-error="{name}"]')
    assert notices.count() == 1
    assert "unreadable" in notices.text_content().lower()
    if name in VISIBLE:
        assert page.locator(f"#{name} [data-read-error]").count() == 1
        assert "None." not in page.locator(f"#{name}").text_content()


@pytest.mark.feature("ledger-page-bounded-section-loads")
@pytest.mark.browser
def test_all_reads_start_and_siblings_render_while_meta_is_pending(section_page: tuple[Any, dict[str, Any]]) -> None:
    page, state = section_page
    page.add_init_script("""(() => {
      const original = window.fetch;
      window.fetch = (url, options) => String(url).includes('/sections/meta') || String(url).endsWith('/summary')
        ? new Promise(resolve => { window.releaseMeta = () => resolve(original(url, options)); })
        : original(url, options);
    })()""")
    page.goto(PAGE_URL)
    readable_siblings(page)
    assert set(READS) - {"sections/meta"} <= state["calls"].keys()
    page.evaluate("window.releaseMeta()")


@pytest.mark.feature("ledger-page-bounded-section-loads")
@pytest.mark.browser
def test_a_failed_section_retries_without_reading_successful_siblings(section_page: tuple[Any, dict[str, Any]]) -> None:
    page, state = section_page
    state["failed"].add("sections/notes")
    page.goto(PAGE_URL)
    readable_siblings(page, "notes")
    page.wait_for_selector('[data-read-error="notes"]', state="attached", timeout=15000)
    before = state["calls"].copy()
    state["failed"].clear()
    page.wait_for_function(
        "() => document.querySelector('#notes').textContent.includes('Note readable')", timeout=15000
    )
    assert page.locator('[data-read-error="notes"]').count() == 0
    for resource in READS:
        if resource != "sections/notes":
            assert state["calls"][resource] == before[resource]


@pytest.mark.feature("ledger-page-bounded-section-loads")
@pytest.mark.parametrize("resource", [name for name in SWARM_READS if name != "swarm/findings"])
@pytest.mark.browser
def test_one_failed_swarm_part_leaves_the_other_strips_shown(
    section_page: tuple[Any, dict[str, Any]], resource: str
) -> None:
    page, state = section_page
    state["failed"].add(resource)
    page.goto(PAGE_URL)
    readable_siblings(page)
    page.locator("#tab-swarm").click()
    name = resource.rsplit("/", 1)[-1]
    page.wait_for_selector(f'[data-read-error="swarm/{name}"]', state="visible", timeout=15000)
    if name != "agents":
        page.wait_for_function(
            "() => document.querySelector('#swarm-agents').textContent.includes('engineer readable')", timeout=15000
        )
    if name != "config":
        assert page.locator("#swarm-name").text_content() == "Independent swarm"


@pytest.mark.feature("ledger-page-bounded-section-loads")
@pytest.mark.browser
def test_the_unreadable_line_is_muted_and_a_planted_emphasis_fails(section_page: tuple[Any, dict[str, Any]]) -> None:
    page, state = section_page
    state["failed"].add("sections/notes")
    page.goto(PAGE_URL)
    page.wait_for_selector('[data-read-error="notes"]', state="attached", timeout=15000)
    script = """() => {
      const node = document.querySelector('[data-read-error="notes"]');
      const reference = document.createElement("span");
      reference.style.color = "var(--dim)";
      node.parentElement.append(reference);
      const muted = getComputedStyle(node).color === getComputedStyle(reference).color;
      reference.remove();
      return muted && node.textContent.includes("unreadable") && !node.textContent.includes("None.");
    }"""
    assert page.evaluate(script)
    page.locator('[data-read-error="notes"]').evaluate('node => node.style.color = "var(--text)"')
    assert not page.evaluate(script)


def ledger_change(page: Any, change: dict[str, Any]) -> None:
    page.evaluate(
        """async change => {
      const main = document.querySelector("script[type=module]").src;
      const seed = await import(new URL("seed.js", main));
      seed.receiveChange(change);
    }""",
        change,
    )


@pytest.mark.feature("ledger-page-bounded-section-loads")
@pytest.mark.browser
def test_a_row_patch_retries_a_failed_first_page_without_losing_untouched_rows(
    section_page: tuple[Any, dict[str, Any]],
) -> None:
    page, state = section_page
    view = state["view"]
    view["tasks"] = [*view["tasks"], {"id": "t2", "title": "Untouched task", "state": "open"}]
    state["failed"].add("tasks")
    page.goto(PAGE_URL)
    page.locator("#tasks-box").evaluate("box => box.open = true")
    page.wait_for_selector('[data-read-error="tasks"]', state="visible", timeout=15000)
    state["failed"].clear()
    changed = {**view["tasks"][0], "title": "Changed task"}
    view["tasks"][0] = changed
    view["_meta"]["rev"] = 2
    ledger_change(
        page,
        {
            "rev": 2,
            "from": 1,
            "patch": {"o": {"tasks": {"u": [changed], "add": [], "drop": 0}}},
            "rows": {"tasks": {"u": ["t1"], "gone": []}},
        },
    )
    page.wait_for_function(
        """() => {
      const body = document.querySelector("#tasks").textContent;
      return body.includes("Untouched task") && body.includes("Changed task");
    }""",
        timeout=15000,
    )
    assert page.locator('[data-read-error="tasks"]').count() == 0


HELD_READS = """(() => {
  const original = window.fetch;
  const named = /\\/ledgers\\/[^/]+\\/(sections\\/|swarm\\/|(tasks|phases|followups|alerts|slices|freezes|notifications)\\?)/;
  window.heldReads = [];
  window.mostReads = 0;
  let running = 0;
  window.fetch = (url, options) => {
    if (!named.test(String(url)) || new URL(url, location.href).pathname.endsWith("/swarm/models")) return original(url, options);
    running++;
    window.mostReads = Math.max(window.mostReads, running);
    return new Promise((resolve) => window.heldReads.push(resolve))
      .then(() => original(url, options))
      .finally(() => { running--; });
  };
  window.releaseReads = () => { for (const resolve of window.heldReads.splice(0)) resolve(); };
})()"""


@pytest.mark.feature("ledger-page-bounded-section-loads")
@pytest.mark.browser
def test_the_page_holds_its_section_reads_to_the_read_cap(section_page: tuple[Any, dict[str, Any]]) -> None:
    page, state = section_page
    state["failed"].add("sections/notes")
    page.add_init_script(HELD_READS)
    page.goto(PAGE_URL)
    cap = page.evaluate(
        """async () => {
      const main = document.querySelector("script[type=module]").src;
      return (await import(new URL("read_state.js", main))).READS_AT_ONCE;
    }"""
    )
    assert 0 < cap < len(READS)
    page.wait_for_function(f"() => window.heldReads.length === {cap}", timeout=15000)
    page.wait_for_timeout(500)
    assert page.evaluate("window.heldReads.length") == cap
    page.evaluate("() => { window.releasing = setInterval(window.releaseReads, 20); }")
    readable_siblings(page, "notes")
    page.wait_for_selector('[data-read-error="notes"]', state="attached", timeout=15000)
    page.wait_for_function("() => window.heldReads.length === 0 && window.mostReads > 0", timeout=15000)
    assert page.evaluate("window.mostReads") == cap


LEDGER_READS_NEVER_ANSWER = """(() => {
  const original = window.fetch;
  const ledger = /\\/ledgers\\/[^/]+\\/(sections\\/|(tasks|phases|followups|alerts|slices|freezes|plans|notifications)\\?)/;
  window.fetch = (url, options) => (ledger.test(String(url)) ? new Promise(() => {}) : original(url, options));
})()"""


@pytest.mark.feature("swarm-tab-tables-asked-first")
@pytest.mark.browser
def test_the_swarm_tables_fill_while_no_ledger_section_has_answered(
    section_page: tuple[Any, dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    page, state = section_page
    monkeypatch.setitem(SWARM, "quota", QUOTA)
    page.add_init_script(LEDGER_READS_NEVER_ANSWER)
    page.goto(f"{PAGE_URL}#swarm")
    for table, text in {
        "swarm-quota": "account readable",
        "swarm-hives": "hive readable",
        "swarm-agents": "engineer readable",
    }.items():
        page.wait_for_function(
            "([id, text]) => document.getElementById(id).textContent.includes(text)", arg=[table, text], timeout=15000
        )
    assert {name: state["calls"][name] for name in ("api/v1/hives", "swarm/quota", "swarm/agents")} == {
        "api/v1/hives": 1,
        "swarm/quota": 1,
        "swarm/agents": 1,
    }


@pytest.mark.feature("swarm-tab-tables-asked-first")
@pytest.mark.browser
def test_a_page_opened_on_the_ledger_tab_never_asks_the_hives(section_page: tuple[Any, dict[str, Any]]) -> None:
    page, state = section_page
    page.goto(PAGE_URL)
    readable_siblings(page)
    page.wait_for_function(SWARM_SETTLED, timeout=15000)
    assert state["calls"]["api/v1/hives"] == 0


@pytest.mark.feature("ledger-page-bounded-section-loads")
@pytest.mark.browser
def test_a_failed_reread_keeps_the_shown_rows_and_adds_one_unreadable_line(
    section_page: tuple[Any, dict[str, Any]],
) -> None:
    page, state = section_page
    page.goto(PAGE_URL)
    readable_siblings(page)
    state["failed"].add("sections/notes")
    ledger_change(page, {"rev": 2, "from": 1, "patch": {"o": {"notes": {}}}, "rows": {}})
    page.wait_for_selector('#notes [data-read-error="notes"]', state="attached", timeout=15000)
    assert "Note readable" in page.locator("#notes").text_content()
    assert page.locator('[data-read-error="notes"]').count() == 1


@pytest.mark.feature("ledger-page-bounded-section-loads")
@pytest.mark.parametrize("pending", ["meta", "notes"])
@pytest.mark.browser
def test_a_change_during_boot_reconciles_before_an_older_read_can_overwrite_it(
    section_page: tuple[Any, dict[str, Any]], pending: str
) -> None:
    page, state = section_page
    page.add_init_script(
        """(() => {
      const pending = "__PENDING__";
      const original = window.fetch;
      let first = true;
      window.fetch = (url, options) => {
        const response = original(url, options);
        if (first && String(url).includes("/sections/" + pending)) {
          first = false;
          return response.then(reply => new Promise(resolve => { window.releaseOld = () => resolve(reply); }));
        }
        return response;
      };
    })();""".replace("__PENDING__", pending)
    )
    page.goto(PAGE_URL)
    page.wait_for_function("() => typeof window.releaseOld === 'function'", timeout=15000)
    newer = {**state["view"]["notes"][0], "text": "Newer note"}
    state["view"]["notes"] = [newer]
    state["view"]["_meta"]["rev"] = 2
    ledger_change(page, {"rev": 2, "from": 1, "patch": {"o": {"notes": {"v": [newer]}}}, "rows": {}})
    page.wait_for_function("() => document.querySelector('#notes').textContent.includes('Newer note')", timeout=15000)
    page.evaluate("window.releaseOld()")
    page.wait_for_function(
        """async () => {
      const main = document.querySelector("script[type=module]").src;
      const sync = await import(new URL("sync.js", main));
      await sync.loaded;
      return document.querySelector("#notes").textContent.includes("Newer note");
    }""",
        timeout=15000,
    )


@pytest.mark.feature("ledger-page-bounded-section-loads")
@pytest.mark.parametrize("name", ["slices", "freezes"])
@pytest.mark.browser
def test_metadata_recovery_finishes_the_complete_open_sections(
    section_page: tuple[Any, dict[str, Any]], name: str
) -> None:
    page, state = section_page
    state["view"][name] = [{"id": f"{name}-{at}", "verb": "focus", "target": f"tasks/t{at}"} for at in range(120)]
    state["failed"].add("sections/meta")
    page.goto(PAGE_URL)
    page.wait_for_selector('[data-read-error="meta"]', state="attached", timeout=15000)
    state["failed"].clear()
    page.wait_for_function(
        """async name => {
      const main = document.querySelector("script[type=module]").src;
      const sync = await import(new URL("sync.js", main));
      return sync.doc[name].length === 120;
    }""",
        arg=name,
        timeout=15000,
    )


@pytest.mark.feature("ledger-page-bounded-section-loads")
@pytest.mark.parametrize("pending", [False, True])
@pytest.mark.browser
def test_metadata_observation_does_not_acknowledge_unread_section_changes(
    section_page: tuple[Any, dict[str, Any]], pending: bool
) -> None:
    page, state = section_page
    page.goto(PAGE_URL)
    readable_siblings(page)
    page.wait_for_function(
        """async () => {
      const main = document.querySelector("script[type=module]").src;
      await (await import(new URL("sync.js", main))).loaded;
      return true;
    }""",
        timeout=15000,
    )
    if pending:
        page.evaluate("""() => {
          const original = window.fetch;
          let first = true;
          window.fetch = (url, options) => {
            const response = original(url, options);
            if (first && String(url).includes("/sections/notes")) {
              first = false;
              return response.then(reply => new Promise(resolve => { window.releaseOld = () => resolve(reply); }));
            }
            return response;
          };
        }""")
    state["view"]["_meta"]["rev"] = 3
    parts = {"_meta": {"v": {"rev": 3}}}
    if pending:
        parts["notes"] = {"v": state["view"]["notes"]}
    ledger_change(page, {"rev": 2, "from": 1, "patch": {"o": parts}, "rows": {}})
    page.wait_for_function(
        """async () => {
      const main = document.querySelector("script[type=module]").src;
      const sync = await import(new URL("sync.js", main));
      return sync.meta.rev === 3;
    }""",
        timeout=15000,
    )
    if pending:
        page.wait_for_function("() => typeof window.releaseOld === 'function'", timeout=15000)
    newer = {**state["view"]["notes"][0], "text": "Late section update"}
    state["view"]["notes"] = [newer]
    ledger_change(page, {"rev": 3, "from": 2, "patch": {"o": {"notes": {"v": [newer]}}}, "rows": {}})
    page.wait_for_function(
        "() => document.querySelector('#notes').textContent.includes('Late section update')", timeout=15000
    )
    if pending:
        page.evaluate("window.releaseOld()")
        page.wait_for_function(
            "() => document.querySelector('#notes').textContent.includes('Late section update')", timeout=15000
        )
