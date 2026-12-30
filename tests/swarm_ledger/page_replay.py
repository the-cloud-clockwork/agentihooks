import argparse
import datetime
import json
import re
import sys
import threading
import time
import urllib.parse
from collections import Counter
from collections.abc import Collection
from contextlib import ExitStack
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any, cast
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from tests.swarm_ledger.ledger_page import view_page

INPUTS = json.loads(Path(__file__).with_name("page_replay.json").read_text())
SLUG = "replay"
VIEWPORT = {"width": 1920, "height": 1080}
START = datetime.datetime(2026, 10, 6, 15, 30, tzinfo=datetime.UTC)
CLOCK_FROM_MS = int((START - datetime.timedelta(seconds=10)).timestamp() * 1000)
CLOCK_STAMP = "<page clock>"
REQUEST = re.compile(r"[A-Z]+ /[^\s?#]*")
SIDES = {"removed": "base", "added": "head"}
PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010806000000"
    "1f15c4890000000d49444154789c6360f8cfc0f01f0005000201e22f7c2a0000000049454e44ae426082"
)
DETERMINISTIC = """(() => {
  let n = 0;
  crypto.randomUUID = () => `00000000-0000-4000-8000-${String(++n).padStart(12, "0")}`;
  let seed = 7;
  Math.random = () => { seed = (seed * 16807) % 2147483647; return seed / 2147483647; };
  const folds = "plan-ledger:replay:fold";
  if (!localStorage.getItem(folds)) localStorage.setItem(folds, JSON.stringify(Object.fromEntries(
    ["notes-box", "questions-box", "phases-box", "followups-box"].map((id) => [id, true]))));
  window.__inflight = 0;
  const send = window.fetch;
  window.fetch = function (...args) {
    window.__inflight++;
    const answer = send.apply(this, args);
    answer.finally(() => { window.__inflight--; }).catch(() => {});
    return answer;
  };
})();"""
JUMP = """() => {
  const pick = document.getElementById("jump-to");
  pick.value = "sec-followups";
  pick.dispatchEvent(new Event("change", { bubbles: true }));
}"""
FLUSH = """() => {
  const token = {};
  window.__probe = token;
  window.__flushed = false;
  const probe = new IntersectionObserver(() => {
    probe.disconnect();
    if (window.__probe === token) window.__flushed = true;
  });
  probe.observe(document.documentElement);
}"""
FLUSHED = "() => window.__flushed"
CAPTURE = """() => {
  const body = document.body.cloneNode(true);
  const removed = window.__removed || [];
  const kept = (el) => !removed.some((selector) => el.closest(selector));
  const hidden = (id) => { const el = document.getElementById(id); return !!el && !kept(el); };
  const parsed = (raw) => { try { return JSON.parse(raw); } catch { return null; } };
  for (const s of body.querySelectorAll("script")) s.remove();
  for (const selector of removed) for (const el of body.querySelectorAll(selector)) el.remove();
  for (const el of body.querySelectorAll('[class=""]')) el.removeAttribute("class");
  const storage = {};
  for (let i = 0; i < localStorage.length; i++) storage[localStorage.key(i)] = localStorage.getItem(localStorage.key(i));
  if (removed.length) {
    for (const [key, raw] of Object.entries(storage)) {
      const value = parsed(raw);
      if (!value || typeof value !== "object" || Array.isArray(value) || !Object.keys(value).some(hidden)) continue;
      storage[key] = JSON.stringify(Object.fromEntries(Object.entries(value).filter(([id]) => !hidden(id))));
    }
  }
  const fields = [...document.querySelectorAll("input, textarea, select")].filter(kept).map((el) =>
    [el.id || el.dataset.focus || el.getAttribute("aria-label") || el.tagName, el.value, !!el.checked, !!el.disabled]);
  const main = document.getElementById("main-content");
  const boxes = [...document.querySelectorAll("[id]")].filter((el) => el.tagName !== "SCRIPT" && kept(el)).map((el) => {
    const r = el.getBoundingClientRect();
    const scroll = el !== main && main.contains(el) && el.getClientRects().length ? main.scrollTop : 0;
    return [el.id, Math.round(r.x), Math.round(r.y + scroll), Math.round(r.width), Math.round(r.height)];
  });
  const active = document.activeElement;
  return { title: document.title, hash: location.hash, html: body.outerHTML, fields, boxes,
    storage: Object.fromEntries(Object.entries(storage).sort()),
    focus: active ? active.id || (active.dataset && active.dataset.focus) || active.tagName : "" };
}"""


FEED = {
    f"/api/v1/ledgers/{SLUG}",
    f"/api/v1/ledgers/{SLUG}/summary",
    f"/api/v1/ledgers/{SLUG}/sections/marks",
    f"/api/v1/ledgers/{SLUG}/swarm",
}
PAGED = ("tasks", "phases", "followups", "alerts", "notifications", "slices", "freezes")


def open_state(name: str, row: dict) -> str | None:
    if row.get("deleted") or closed_row(name, row):
        return None
    if row.get("out_of_scope"):
        return "out"
    return (row.get("state") or "open") if name == "tasks" else "open"


def closed_row(name: str, row: dict) -> bool:
    if name not in ("phases", "tasks", "questions", "followups", "alerts") or row.get("out_of_scope"):
        return False
    if name == "questions":
        return any(not answer.get("deleted") for answer in row.get("answers") or [])
    if name == "alerts":
        return row.get("state") == "done"
    return bool(row.get("done")) or row.get("state") == "done"


def summary_of(state: dict) -> dict:
    data = {key: value for key, value in state.items() if key not in (*PAGED, "marks")}
    data["sections"] = {}
    for name in PAGED:
        states: dict[str, int] = {}
        for row in state.get(name) or []:
            if (found := open_state(name, row)) is not None:
                states[found] = states.get(found, 0) + 1
        data["sections"][name] = {"open": sum(states.values()), "states": states}
    return data


class FakeApi:
    def __init__(self, limits, phase_status):
        self.requests = []
        self.dialogs = []
        self.rev = INPUTS["doc"]["_meta"]["rev"]
        self.limits = limits
        self.phase_status = phase_status({"tasks": [], **INPUTS["doc"]})

    def state(self):
        doc = json.loads(json.dumps(INPUTS["doc"]))
        doc["_meta"].update(rev=self.rev, limits=self.limits)
        doc["phase_status"] = self.phase_status
        return doc

    def note(self, request):
        parts = urllib.parse.urlsplit(request.url)
        path = parts.path
        if request.method == "GET" and (path in FEED or "state=open" in parts.query):
            return path
        raw = request.post_data_buffer
        body = None if raw is None else f"{len(raw)} bytes"
        if raw and request.headers.get("content-type", "").startswith("application/json"):
            body = json.loads(raw)
        self.requests.append(
            {
                "method": request.method,
                "path": path,
                "type": request.headers.get("content-type", ""),
                "token": "x-ledger-token" in request.headers,
                "body": body,
            }
        )
        return path

    def handle(self, route: Any) -> None:
        request = route.request
        path = self.note(request)
        if path.startswith(f"/api/v1/ledgers/{SLUG}/files/"):
            self.requests.pop()
            return self.media(route) if "/files/media/" in path else self.artifact(route)
        if path == f"/api/v1/ledgers/{SLUG}/saves":
            if request.method == "PUT":
                self.rev += 1
            return route.fulfill(json={**self.state(), "rejected": []})
        if path == f"/api/v1/ledgers/{SLUG}/swarm/controls":
            return route.fulfill(json=INPUTS["swarm"])
        if path == f"/api/v1/ledgers/{SLUG}/events":
            state = self.state()
            body = (
                f"id: c0\nevent: snapshot\ndata: {json.dumps({'ledger': state, 'swarm': INPUTS['swarm']})}\n\n"
                f"id: c0\nevent: open\ndata: {json.dumps({'rev': self.rev, 'swarm': INPUTS['swarm']})}\n\n"
            )
            return route.fulfill(body=body, content_type="text/event-stream")
        if path == f"/api/v1/ledgers/{SLUG}/summary":
            return route.fulfill(json={"data": summary_of(self.state()), "revision": "r"})
        if path == f"/api/v1/ledgers/{SLUG}/sections/marks":
            marks = self.state().get("marks") or {"held": []}
            return route.fulfill(json={"data": marks, "revision": "r"})
        if "state=open" in urllib.parse.urlsplit(request.url).query:
            return route.fulfill(json=view_page(cast(dict[str, Any], self.state()), path.rsplit("/", 1)[1]))
        if path == "/api/v1/layout":
            return route.fulfill(json={"data": {}})
        if path == f"/api/v1/ledgers/{SLUG}/uploads/media":
            return route.fulfill(json=INPUTS["upload"])
        return route.fulfill(status=404, body="not recorded")

    def media(self, route):
        self.note(route.request)
        return route.fulfill(body=PNG, content_type="image/png")

    def artifact(self, route):
        name = self.note(route.request).rsplit("/", 1)[1]
        kind = "application/json" if name.endswith(".json") else "text/markdown"
        return route.fulfill(body=INPUTS["artifacts"][name], content_type=f"{kind}; charset=utf-8")

    def take(self):
        out = sorted(self.requests, key=lambda r: json.dumps(r, sort_keys=True))
        dialogs = self.dialogs
        self.requests, self.dialogs = [], []
        return out, dialogs


def quiet(page):
    last, same = None, 0
    deadline = time.monotonic() + 10
    page.evaluate(FLUSH)
    while time.monotonic() < deadline:
        page.wait_for_function(FLUSHED, polling=10, timeout=max(1, (deadline - time.monotonic()) * 1000))
        now = page.evaluate(f"() => [window.__inflight, JSON.stringify(({CAPTURE})())]")
        page.evaluate(FLUSH)
        same = same + 1 if now[0] == 0 and now == last else 0
        if same == 3:
            return now
        last = now
    raise TimeoutError("the page did not settle")


def settle(page, ms=0):
    quiet(page)
    while ms > 0:
        page.clock.run_for(min(ms, 1000))
        ms -= 1000
        quiet(page)
    before = None
    for _ in range(10):
        page.clock.run_for(20)
        now = quiet(page)
        if now == before:
            return
        before = now
    raise TimeoutError("the page kept changing on each clock tick")


def unclock(value: object) -> object:
    """Replace every number the page's fake clock produced with one marker, keeping everything else."""
    if isinstance(value, dict):
        return {key: unclock(item) for key, item in value.items()}
    if isinstance(value, list):
        return [unclock(item) for item in value]
    if isinstance(value, int) and not isinstance(value, bool) and value >= CLOCK_FROM_MS:
        return CLOCK_STAMP
    return value


def unclocked(results: list) -> list:
    """Normalise storage stamps in recorded steps, since settle ticks make them differ between equivalent replays."""
    for result in results:
        storage = result["page"]["storage"]
        for key, raw in storage.items():
            try:
                parsed = json.loads(raw)
            except ValueError:
                continue
            storage[key] = json.dumps(unclock(parsed), ensure_ascii=False, separators=(",", ":"))
    return results


def valid_entry(entry: object) -> bool:
    if not isinstance(entry, dict):
        return False
    kinds = [kind for kind in ("selector", "request") if kind in entry]
    if len(kinds) != 1 or set(entry) != {kinds[0], "order", "matches"}:
        return False
    name, order, matches = entry[kinds[0]], entry["order"], entry["matches"]
    if not all(isinstance(text, str) and text.strip() for text in (name, order)):
        return False
    return type(matches) is int and matches > 0 and (kinds[0] == "selector" or bool(REQUEST.fullmatch(name)))


def non_empty_texts(value: object) -> bool:
    return isinstance(value, list) and bool(value) and all(isinstance(text, str) and text.strip() for text in value)


def load_contract(path: Path, side: str = "removed") -> tuple[dict[str, int], dict[str, int]]:
    contract = json.loads(path.read_text())
    contract = contract if isinstance(contract, dict) else {}
    lists = [contract[key] for key in SIDES if key in contract]
    if (
        not set(contract) <= {"reviewed_by", *SIDES}
        or not lists
        or not all(isinstance(entries, list) and entries and all(map(valid_entry, entries)) for entries in lists)
        or not non_empty_texts(contract.get("reviewed_by"))
    ):
        raise SystemExit(
            f"{path}: an expected page change contract holds reviewed_by, a list of reviewers, and removed or added, "
            "lists of entries that each name a selector or a METHOD /path request, the operator order behind it "
            "and how many it matches"
        )
    for key in SIDES:
        entries = contract.get(key, [])
        names = {(kind, entry[kind]) for entry in entries for kind in ("selector", "request") if kind in entry}
        if len(names) != len(entries):
            raise SystemExit(f"{path}: each {key} selector and request is named once")
    entries = contract.get(side, [])
    return (
        {entry["selector"]: entry["matches"] for entry in entries if "selector" in entry},
        {entry["request"]: entry["matches"] for entry in entries if "request" in entry},
    )


def removal(selectors: Collection[str]) -> str:
    hidden = json.dumps(",".join(selectors) + "{display:none !important}")
    matches = json.dumps(",".join(selectors))
    return f"""(() => {{
  window.__removed = {json.dumps(list(selectors))};
  const sheet = new CSSStyleSheet();
  sheet.replaceSync({hidden});
  document.adoptedStyleSheets = [...document.adoptedStyleSheets, sheet];
  const hide = () => {{ for (const el of document.querySelectorAll({matches})) if (!el.hidden) el.hidden = true; }};
  new MutationObserver(hide).observe(document, {{ childList: true, subtree: true, attributes: true, attributeFilter: ["hidden"] }});
  hide();
}})();"""


def seen(page, selectors) -> dict[str, int]:
    selectors = list(selectors)
    counts = page.evaluate("(all) => all.map((s) => document.querySelectorAll(s).length)", selectors)
    return dict(zip(selectors, counts, strict=True))


def mismatched(contract: dict[str, int], shown: dict[str, int], side: str = "base") -> list[str]:
    return [
        f"{selector} names {matches} elements but the most the {side} page shows at once is {shown.get(selector, 0)}"
        for selector, matches in contract.items()
        if shown.get(selector, 0) != matches
    ]


def miscounted(named: dict[str, int], made: Counter[str], side: str) -> list[str]:
    return [
        f"{request} names {matches} requests but the {side} page makes {made[request]}"
        for request, matches in named.items()
        if made[request] != matches
    ]


def unnamed(requests: list[dict], named: dict[str, int], made: Counter[str]) -> list[dict]:
    calls = [f"{request['method']} {request['path']}" for request in requests]
    made.update(call for call in calls if call in named)
    return [request for request, call in zip(requests, calls, strict=True) if call not in named]


def steps():
    def type_line(page, selector, text):
        page.focus(selector)
        page.keyboard.type(text)
        page.keyboard.press("Enter")

    return [
        ("load", lambda page: None),
        ("poll", lambda page: settle(page, 2000)),
        ("swarm tab", lambda page: page.click("#tab-swarm")),
        ("autonomy full", lambda page: page.click('#swarm-modes button[data-autonomy="full"]')),
        ("raise eng cap", lambda page: page.click('button[data-swarm="eng_up"]')),
        ("apply caps", lambda page: page.click('button[data-swarm="apply"]')),
        ("gate mode", lambda page: page.click('button[data-gate="watch"][data-gate-mode="off"]')),
        ("lift gate", lambda page: page.dispatch_event('button[data-lift="talk"]', "click")),
        ("restore choice", lambda page: page.dispatch_event('button[data-restore-choice="resume"]', "click")),
        ("refresh quota", lambda page: page.click("#quota-refresh")),
        ("terminate", lambda page: page.dispatch_event('button[data-terminate="ci@replay-4"]', "click")),
        ("stop now", lambda page: page.click('button[data-swarm="stop_now"]')),
        ("grip keyboard", lambda page: (page.focus('[data-grip="height"] >> nth=0'), page.keyboard.press("ArrowDown"))),
        ("layout saved", lambda page: settle(page, 400)),
        ("message agent", lambda page: page.dispatch_event('button[data-message="engineer@replay-2"]', "click")),
        ("chat send", lambda page: type_line(page, "#chat-input", "please rebase")),
        ("chat close", lambda page: page.click("#chat-close")),
        ("ledger tab", lambda page: page.click("#tab-ledger")),
        ("sections all", lambda page: page.click("#sections-all")),
        ("comments all", lambda page: page.click("#comments-all")),
        ("check phase", lambda page: page.click('[data-focus="check:phases/p2"]')),
        ("add comment", lambda page: page.click("#item-phases-p3 button.add")),
        ("type comment", lambda page: type_line(page, '[data-focus="compose:phases/p3/comments"]', "Looks **good**")),
        ("answer", lambda page: page.click("#item-questions-q2 .thread button.add")),
        ("type answer", lambda page: type_line(page, '[data-focus="compose:questions/q2/answers"]', "The master")),
        ("edit note", lambda page: page.click("#item-notes-n1 .entry-actions button >> nth=0")),
        ("save note", lambda page: (page.keyboard.type(" now"), page.keyboard.press("Enter"))),
        ("rank", lambda page: page.select_option('[data-focus="rank:tasks/t2"]', "urgent")),
        ("scope", lambda page: page.click('[data-focus="scope:followups/f1"]')),
        ("approve priority", lambda page: page.click("#item-priorities-pr1 button.approve")),
        ("clear priority", lambda page: page.click("#item-priorities-pr2 button.danger")),
        ("bell", lambda page: page.click("#bell")),
        ("notice jump", lambda page: page.click("#notifs .notif-text >> nth=0")),
        ("alerts", lambda page: page.click("#alert-fab")),
        ("claim alert", lambda page: page.click("#alerts .alert-claim")),
        (
            "close alert",
            lambda page: (
                page.click("#alerts .alert-done >> nth=0"),
                type_line(page, "#alerts input >> nth=0", "Trimmed"),
            ),
        ),
        ("artifacts", lambda page: page.click("#art-fab")),
        ("open markdown", lambda page: page.click("#art-list .art-title >> text=Plan summary")),
        ("close markdown", lambda page: page.keyboard.press("Escape")),
        ("open json", lambda page: page.click("#art-list .art-title >> text=Data dump")),
        ("close json", lambda page: page.click("dialog .image-close")),
        ("restore artifact", lambda page: page.click("#art-trash button")),
        ("close artifacts", lambda page: page.click("#art-close")),
        ("pick swarm", lambda page: (page.click("#chat-to-pick"), page.click('#chat-to-menu [data-to="swarm"]'))),
        (
            "attach",
            lambda page: page.set_input_files(
                "#chat-panel input[type=file]", files=[{"name": "a.png", "mimeType": "image/png", "buffer": PNG}]
            ),
        ),
        ("send with image", lambda page: type_line(page, "#chat-input", "see image")),
        ("open image", lambda page: page.click("#chat-log .thumb >> nth=0")),
        ("close image", lambda page: page.keyboard.press("Escape")),
        ("escape chat", lambda page: page.keyboard.press("Escape")),
        ("outline", lambda page: page.dispatch_event("#outline-toggle", "click")),
        ("outline pick", lambda page: page.click('#outline a[data-target="item-tasks-t5"]')),
        ("outline all", lambda page: page.click("#outline-all")),
        ("jump to", lambda page: page.evaluate(JUMP)),
        (
            "title",
            lambda page: (
                page.click("#title-edit"),
                page.fill("#title-input", "Renamed ledger"),
                page.keyboard.press("Enter"),
            ),
        ),
        ("sync", lambda page: page.click("#sync")),
        ("stats sync", lambda page: page.click("#stats-sync")),
        ("later", lambda page: settle(page, 31000)),
        ("reload", lambda page: page.reload()),
        ("hash swarm", lambda page: page.goto(page.url.split("#")[0] + "#swarm")),
    ]


def serve(root: Path, folder: Path, stack: ExitStack):
    sys.path.insert(0, str(root / "scripts/swarm_ledger"))
    sys.path.insert(1, str(root))
    from scripts.swarm_ledger import ledger_server, new_ledger

    core = ledger_server.core
    folder.mkdir(parents=True, exist_ok=True)
    stack.enter_context(patch.object(core, "LEDGER_DIR", folder))
    stack.enter_context(patch.object(core, "now_ms", lambda: 1791300000000))
    stack.enter_context(patch.object(new_ledger.secrets, "token_hex", lambda n: "1" * (2 * n)))
    stack.enter_context(patch.object(new_ledger.secrets, "token_urlsafe", lambda n: "1" * 64))
    new_ledger.create(SLUG, INPUTS["content"])
    server = ThreadingHTTPServer(("127.0.0.1", 0), ledger_server.Handler)
    server.daemon_threads = False
    host = f"127.0.0.1:{server.server_port}"
    stack.enter_context(patch.object(ledger_server, "ALLOWED_HOSTS", {host}))
    stack.enter_context(patch.object(ledger_server, "ALLOWED_ORIGINS", {f"http://{host}"}))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    stack.callback(thread.join)
    stack.callback(server.server_close)
    stack.callback(server.shutdown)
    return f"http://{host}/{SLUG}"


def record(
    root: Path,
    folder: Path,
    hidden: dict[str, int] | None = None,
    named: dict[str, int] | None = None,
    side: str = "base",
) -> list:
    from playwright.sync_api import sync_playwright

    from tests.swarm_ledger.chrome import launch

    hidden = hidden or {}
    named = named or {}
    results = []
    shown = {}
    made: Counter[str] = Counter()
    with ExitStack() as stack:
        url = serve(root, folder, stack)
        pw = stack.enter_context(sync_playwright())
        browser = launch(pw)
        stack.callback(browser.close)
        context = browser.new_context(viewport=VIEWPORT, locale="en-US", timezone_id="UTC")
        from scripts.swarm_ledger import ledger_server

        api = FakeApi(ledger_server.PAGE_LIMITS, ledger_server.ports.swarm().phase_state.status)
        context.add_init_script(DETERMINISTIC)
        if hidden:
            context.add_init_script(removal(hidden))
        context.route("**/media/**", api.media)
        context.route("**/artifacts/**", api.artifact)
        context.route("**/api/**", api.handle)
        page = context.new_page()
        page.clock.install(time=START - datetime.timedelta(seconds=10))
        page.clock.pause_at(START)
        page.on("dialog", lambda dialog: (api.dialogs.append(dialog.message), dialog.accept()))
        errors = []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.goto(url)
        for name, act in steps():
            act(page)
            settle(page)
            for selector, count in seen(page, hidden).items():
                shown[selector] = max(count, shown.get(selector, 0))
            requests, dialogs = api.take()
            results.append(
                {
                    "step": name,
                    "page": page.evaluate(CAPTURE),
                    "requests": unnamed(requests, named, made),
                    "dialogs": dialogs,
                    "errors": errors[:],
                }
            )
            errors.clear()
    problems = mismatched(hidden, shown, side) + miscounted(named, made, side)
    if problems:
        raise SystemExit(f"the expected page change does not match the {side} page: " + "; ".join(problems))
    return results


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("root", type=Path)
    parser.add_argument("folder", type=Path)
    parser.add_argument("output", type=Path)
    change = parser.add_mutually_exclusive_group()
    change.add_argument("--remove", type=Path)
    change.add_argument("--add", type=Path)
    args = parser.parse_args()
    key = "added" if args.add else "removed"
    contract = args.add or args.remove
    hidden, named = load_contract(contract, key) if contract else ({}, {})
    results = unclocked(record(args.root.resolve(), args.folder, hidden, named, SIDES[key]))
    args.output.write_text(json.dumps(results, indent=1, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    main()
