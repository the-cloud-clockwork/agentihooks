import datetime
import hashlib
import importlib
import json
import sys
from contextlib import ExitStack
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import page_replay as replay  # noqa: E402

LAST = 57
WATCH_FROM = 52
SHEETS = {
    "noanchor": "*, *::before, *::after { overflow-anchor: none !important; }",
    "nocv": "#phases > li, .plan-phases > li { content-visibility: visible !important; }",
}
INSTRUMENT = """(() => {
  const variant = __VARIANT__;
  const forced = variant.startsWith("forced");
  const log = [];
  window.__drift = log;
  window.__driftOn = false;
  let seq = 0;
  let frames = 0;
  const label = (node) => {
    let el = node && node.nodeType === 1 ? node : node && node.parentElement;
    while (el && !el.id) el = el.parentElement;
    return el ? el.id : "";
  };
  const push = (entry) => { if (window.__driftOn && log.length < 8000) log.push([++seq, frames, Date.now(), ...entry]); };
  const look = () => {
    const m = document.getElementById("main-content");
    return m ? [m.scrollTop, m.scrollHeight, m.clientHeight] : [];
  };
  for (const [name, css] of __SHEETS__) {
    if (!variant.includes(name)) continue;
    const sheet = new CSSStyleSheet();
    sheet.replaceSync(css);
    document.adoptedStyleSheets = [...document.adoptedStyleSheets, sheet];
  }
  const native = window.requestAnimationFrame && String(window.requestAnimationFrame).includes("[native code]");
  const realFrame = native ? window.requestAnimationFrame.bind(window) : null;
  window.__realFrame = !!realFrame;
  if (realFrame && variant.includes("frames")) {
    const tick = () => { frames++; realFrame(tick); };
    realFrame(tick);
  }
  const sizes = new ResizeObserver((entries) => {
    const m = document.getElementById("main-content");
    for (const e of entries) {
      const b = e.borderBoxSize && e.borderBoxSize[0];
      push(["resize", e.target.id, b ? b.blockSize : e.contentRect.height, b ? b.inlineSize : e.contentRect.width,
        m ? m.scrollTop : null, m ? m.scrollHeight : null]);
    }
  });
  const watch = (el) => {
    if (el.nodeType !== 1) return;
    if (el.id) sizes.observe(el);
    for (const c of el.querySelectorAll("[id]")) sizes.observe(c);
  };
  const mutations = new MutationObserver((records) => {
    for (const r of records) {
      push(["mut", r.type, label(r.target), r.attributeName || "", r.addedNodes.length, r.removedNodes.length]);
      for (const n of r.addedNodes) watch(n);
    }
    if (forced && window.__driftOn) push(["forced", ...look()]);
  });
  if (window.scheduler && scheduler.postTask) {
    const post = scheduler.postTask.bind(scheduler);
    scheduler.postTask = (callback, options) => post(() => { push(["yield", (options && options.priority) || ""]); return callback(); }, options);
  }
  try {
    new PerformanceObserver((list) => {
      for (const e of list.getEntries()) push(["shift", e.value, (e.sources || []).map((s) =>
        [label(s.node), s.previousRect.y, s.previousRect.height, s.currentRect.y, s.currentRect.height])]);
    }).observe({ type: "layout-shift" });
  } catch (error) {
    window.__shiftError = String(error);
  }
  addEventListener("DOMContentLoaded", () => {
    mutations.observe(document.body, { subtree: true, childList: true, attributes: true, characterData: true });
    const m = document.getElementById("main-content");
    m.addEventListener("scroll", () => push(["scroll", ...look()]), { passive: true });
    watch(document.body);
  });
})();"""
STATE = """() => {
  const m = document.getElementById("main-content");
  const r = m.getBoundingClientRect();
  const box = (c) => { const b = c.getBoundingClientRect(); return [c.id || c.className, b.y, b.height]; };
  return { scrollTop: m.scrollTop, scrollHeight: m.scrollHeight, clientHeight: m.clientHeight, rect: [r.y, r.height],
    anchor: getComputedStyle(m).overflowAnchor, realFrame: window.__realFrame, shiftError: window.__shiftError || "",
    kids: [...m.children].map(box), phases: [...document.querySelectorAll("#phases li[id]")].map(box) };
}"""


def instrument(variant: str) -> str:
    return INSTRUMENT.replace("__VARIANT__", json.dumps(variant)).replace(
        "__SHEETS__", json.dumps(list(SHEETS.items()))
    )


def digest(boxes: list) -> str:
    return hashlib.sha256(json.dumps(boxes).encode()).hexdigest()[:16]


def run(root: Path, folder: Path, variant: str) -> dict:
    from playwright.sync_api import Dialog, sync_playwright

    out = []
    with ExitStack() as stack:
        url = replay.serve(root, folder, stack)
        pw = stack.enter_context(sync_playwright())
        browser = pw.chromium.launch()
        stack.callback(browser.close)
        context = browser.new_context(viewport={"width": 1920, "height": 1080}, locale="en-US", timezone_id="UTC")
        ledger_server = importlib.import_module("ledger_server")

        api = replay.FakeApi(ledger_server.PAGE_LIMITS, ledger_server.ports.swarm().phase_state.status)

        def accept(dialog: Dialog) -> None:
            api.dialogs.append(dialog.message)
            dialog.accept()

        context.add_init_script(replay.DETERMINISTIC)
        context.add_init_script(instrument(variant))
        context.route("**/media/**", api.media)
        context.route("**/artifacts/**", api.artifact)
        context.route("**/api/**", api.handle)
        page = context.new_page()
        page.clock.install(time=replay.START - datetime.timedelta(seconds=10))
        page.clock.pause_at(replay.START)
        page.on("dialog", accept)
        page.goto(url)
        for index, (name, act) in enumerate(replay.steps()):
            if index > LAST:
                break
            if index == WATCH_FROM:
                page.evaluate("() => { window.__driftOn = true; window.__drift.splice(0); }")
            act(page)
            replay.settle(page)
            api.take()
            captured = page.evaluate(replay.CAPTURE)
            entry = {"step": name, "scroll": captured["scroll"], "boxes": digest(captured["boxes"])}
            if index >= WATCH_FROM:
                entry["logs"] = page.evaluate("() => window.__drift.splice(0)")
                entry["state"] = page.evaluate(STATE)
                entry["all"] = captured["boxes"]
            out.append(entry)
        version = browser.version
    return {"variant": variant, "browser": version, "steps": out}


def main() -> None:
    root, folder, output, variant = Path(sys.argv[1]).resolve(), Path(sys.argv[2]), Path(sys.argv[3]), sys.argv[4]
    output.write_text(json.dumps(run(root, folder, variant)))


if __name__ == "__main__":
    main()
