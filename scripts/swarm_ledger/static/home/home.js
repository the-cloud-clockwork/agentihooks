import { monitor } from "./monitor.js";
import { loadTips, readCollection, readLayout, openSession, writeBin, writeLayout, writeLedgerSwarm } from "../js/api.js";
import { clearWarning, leavesSoon, lifeRule, lifeText } from "../js/life_text.js";

const HEADINGS = { home: "HOME", archive: "ARCHIVE", bin: "BIN" };
const asked = new URLSearchParams(location.search).get("view");
const view = Object.hasOwn(HEADINGS, asked) ? asked : "home";
const list = document.getElementById("rows");
const SORT_KEY = "home-sort";
const FIRST = { kind: 1, open: -1, done: -1, swarm: 1, at: -1 };
const SWARM_RANK = { running: 0, paused: 1, stopping: 1, drained: 2, stopped: 3, closed: 5 };
const ICONS = {
  trash: '<path d="M3 6h18"/><path d="M8 6V4h8v2"/><path d="M6 6l1 14h10l1-14"/><path d="M10 11v6M14 11v6"/>',
  restore: '<path d="M3 12a9 9 0 1 0 3-6.7L3 8"/><path d="M3 3v5h5"/>',
  archive: '<path d="M3 4h18v5H3z"/><path d="M5 9v11h14V9"/><path d="M10 13h4"/>',
  home: '<path d="M3 11l9-8 9 8"/><path d="M5 10v10h14V10"/><path d="M10 20v-6h4v6"/>',
};
const HEADS = {
  home: ["Ledger", "Kind:kind", "Overview", ">Open:open", ">Done:done", "Swarm:swarm", ">Activity:at", "Active", ""],
  archive: ["Ledger", "Kind", "Overview", ">Archived", "Active", ""],
  bin: ["Ledger", "Kind", "Overview", ">Deleted", ">Left", ""],
};
const FABS = [["home", "/", "HOME", "home"], ["archive", "/?view=archive", "Archive", "archive"], ["bin", "/?view=bin", "Bin", "trash"]];
const LISTS = { home: "ledgers", archive: "archive", bin: "bin" };
let tips = null;

function h(tag, attrs, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (k === "text") el.textContent = v;
    else if (v !== undefined && v !== null) el.setAttribute(k, v);
  }
  for (const kid of kids) if (kid !== null && kid !== undefined) el.append(kid);
  return el;
}

function icon(name) {
  const box = document.createElement("template");
  box.innerHTML = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${ICONS[name]}</svg>`;
  return box.content.firstChild;
}

function headCell(label) {
  const [text, key] = label.split(":"), name = text.replace(/^>/, "") || "Actions", right = text !== name;
  const cell = h("span", { role: "columnheader", class: right ? "r" : null });
  if (!key) cell.textContent = name;
  else cell.append(h("button", { class: right ? "sort r" : "sort", type: "button", "data-sort": key, "aria-label": name },
    name, h("i", { "aria-hidden": "true", text: "↕" })));
  return cell;
}

function shell() {
  const main = document.querySelector("main"), heading = HEADINGS[view];
  main.className = view;
  document.title = heading;
  main.prepend(h("header", {}, h("a", { class: "logo-link", href: "/", "aria-label": "HOME" }, h("span", { class: "logo", "aria-hidden": "true" })),
    h("span", { class: "brand", text: "agentihooks" }), h("h1", { text: heading }), view === "home" ? null : h("span", { class: "total", id: "total" })));
  if (view === "home") main.before(h("div", { class: "watermark", "aria-hidden": "true" }));
  if (view === "home") main.querySelector("header").after(h("div", { class: "home-grid" }, monitor(), main.querySelector(".panel")));
  main.querySelector(".row.head").replaceChildren(...HEADS[view].map(headCell));
  main.after(h("nav", { class: "fabs", "aria-label": "Ledger navigation" }, ...FABS.filter(([place]) => place !== "home" || view !== "home")
    .map(([place, href, label, name]) => h("a", { class: "fab", id: `${place}-fab`, href, "aria-label": label, "aria-current": place === view ? "page" : null }, icon(name)))));
  main.querySelector("header").after(h("div", { id: "notice", role: "status", "aria-live": "polite", "aria-atomic": "true" }), h("p", { id: "life-rule" }));
  main.querySelector(".panel").setAttribute("aria-describedby", "life-rule");
}

async function collection(path) {
  for (let attempt = 0; attempt < 3; attempt++) {
    const rows = [];
    let cursor = null, restart = false;
    do {
      const resp = await readCollection(path, cursor);
      if (resp.status === 409 || (cursor && resp.status === 400)) { restart = true; break; }
      if (!resp.ok) throw new Error(`the server answered ${resp.status}`);
      const page = await resp.json();
      rows.push(...page.data);
      cursor = page.next_cursor;
    } while (cursor);
    if (!restart) return rows;
  }
  throw new Error("the list kept changing while it was read");
}

function ago(at, now) {
  const minutes = Math.floor((now - at) / 60000);
  for (const [unit, size] of [["d", 1440], ["h", 60], ["m", 1]]) if (minutes >= size) return `${Math.floor(minutes / size)}${unit} ago`;
  return "just now";
}

function stamp(at) {
  const d = new Date(at), pad = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}

function clock(at) {
  const d = new Date(at), pad = (n) => String(n).padStart(2, "0");
  return `${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

function activity(at, now) {
  if (!at) return h("span", { class: "when", text: "unknown" });
  const d = new Date(at);
  return h("time", { class: "when", datetime: d.toISOString().replace(/\.\d+Z$/, "Z"),
    "data-tip": `${stamp(at)} ${clock(at)}`, text: ago(at, now) });
}

function act(cls, act, slug, label, ...kids) {
  return h("button", { class: `act ${cls}`, type: "button", "data-act": act, "data-slug": slug, "aria-label": label }, ...kids);
}

function lifeTip(s) {
  const at = s.leaves_at && `${stamp(s.leaves_at)} ${clock(s.leaves_at)}`;
  if (view === "archive") return at ? `Goes to the bin on ${at}.` : "Stays in the archive until you move it to the bin.";
  if (!at) return "Stays on HOME as long as it works.";
  return s.active ? `Goes to the archive on ${at}, unless it works before then.` : `Goes to the archive on ${at}, unless you check Active.`;
}

function lifeCell(s, now) {
  const box = h("input", { type: "checkbox", "data-life": "", "data-slug": s.slug, "aria-label": `Active: ${s.title}`, "aria-describedby": `life-${s.slug}` });
  box.checked = !!s.active;
  return h("span", { class: "life" }, h("label", { class: leavesSoon(s, now) ? "soon" : null }, box, h("span", { class: "leaves", id: `life-${s.slug}`, "data-tip": lifeTip(s) },
    s.leaves_at ? h("span", { class: "life-state", text: s.active ? "active: " : "not active: " }) : null, lifeText(s, view, now))));
}

function ledgerRow(s, cells, controls, attrs) {
  const row = h("li", { class: "row", role: "row", ...attrs },
    h("span", { class: "title", role: "cell" }, h("a", { href: `/${s.slug}`, "data-tip": s.title, text: s.title })),
    h("span", { class: "kind", text: s.size }), h("span", { class: "ov", "data-tip": s.overview, text: s.overview }),
    ...cells, h("span", { class: "acts" }, ...controls));
  for (const cell of row.children) cell.setAttribute("role", "cell");
  return row;
}

function homeRow(s, now) {
  const state = s.closed_at ? "closed" : s.swarm;
  const cells = [h("span", { class: "num open" }, h("b", { text: String(s.open) }), " open"),
    h("span", { class: "num done" }, h("b", { text: String(s.done) }), " done"),
    h("span", { class: `state s-${state || "none"}`, text: state || "no swarm" }), activity(s.updated_at, now), lifeCell(s, now)];
  const controls = [s.closed_at ? act("reopen", "reopen", s.slug, `Reopen ${s.title}`, "Reopen") : null,
    act("del", "delete", s.slug, `Move ${s.title} to the bin`, icon("trash"))];
  return ledgerRow(s, cells, controls, { "data-slug": s.slug, "data-kind": s.size, "data-open": s.open, "data-done": s.done,
    "data-swarm": SWARM_RANK[state] ?? 4, "data-at": s.updated_at || 0 });
}

function archiveRow(s, now) {
  const cells = [h("span", { class: "deleted", text: stamp(s.archived_at) }), lifeCell(s, now)];
  return ledgerRow(s, cells, [act("restore", "restore", s.slug, `Restore ${s.title} to HOME`, icon("restore"), "Restore"),
    act("del", "delete", s.slug, `Move ${s.title} to the bin`, icon("trash"))], {});
}

function binRow(s) {
  const cells = [h("span", { class: "deleted", text: stamp(s.deleted_at) }),
    h("span", { class: "left", text: `${s.days_left} day${s.days_left === 1 ? "" : "s"} left` })];
  return ledgerRow(s, cells, [act("restore", "restore", s.slug, `Restore ${s.title} to HOME`, icon("restore"), "Restore")], {});
}

async function reopenLedger(b) {
  const session = await openSession(b.dataset.slug);
  if (!session.ok) return session;
  return writeLedgerSwarm(b.dataset.slug, { action: "reopen" });
}

function notice(text, actions = []) {
  const box = document.getElementById("notice");
  box.replaceChildren(...(text ? [h("span", { text })] : []));
  for (const [label, run] of actions) {
    const button = h("button", { type: "button", class: "act", text: label });
    button.addEventListener("click", async () => {
      button.disabled = true;
      try { await run(); } finally { button.disabled = false; }
    });
    box.append(button);
  }
}

async function perform(b) {
  const action = b.dataset.act, slug = b.dataset.slug, unchecked = (shown.get(slug) || {}).active === false;
  b.disabled = true;
  try {
    const response = action === "reopen" ? await reopenLedger(b) : await writeBin(action, slug);
    if (!response.ok) throw new Error("action failed");
  } catch (error) {
    const verb = { delete: "moved to the bin", restore: "restored to HOME", reopen: "reopened" }[action];
    notice(`The ledger could not be ${verb}. Check your connection and try again.`, [["Retry", () => perform(b)]]);
    return;
  } finally {
    b.disabled = false;
  }
  const loaded = await refresh(false);
  const actions = action === "delete" ? [[view === "home" ? "Undo" : "Restore to HOME", () => perform(act("restore", "restore", slug, "Undo"))]] : [];
  if (!loaded) actions.push(["Retry", () => refresh()]);
  const text = { delete: "Ledger moved to the bin. It can be restored for 30 days.",
    restore: `Ledger restored to HOME. Its swarm remains stopped.${unchecked && tips ? ` Check Active there within ${tips.home_hours} hours to keep it.` : ""}`,
    reopen: "Ledger reopened." }[action];
  notice(text + (loaded ? "" : " The list could not be refreshed."), actions);
}

async function setActive(box) {
  const slug = box.dataset.slug, on = box.checked, focused = document.activeElement === box;
  const warning = on ? "" : clearWarning(shown.get(slug), view, Date.now(), tips);
  if (warning && !confirm(warning)) {
    box.checked = true;
    return;
  }
  box.disabled = true;
  try {
    const response = await writeBin(on ? "activate" : "deactivate", slug);
    if (!response.ok) throw new Error("action failed");
  } catch (error) {
    box.checked = !on;
    box.disabled = false;
    if (focused) box.focus();
    notice(`The Active check could not be ${on ? "set" : "cleared"}. Check your connection and try again.`, [["Retry", () => { box.checked = on; return setActive(box); }]]);
    return;
  }
  const loaded = await refresh(false);
  if (loaded) notice("");
  else notice(`The Active check is ${on ? "set" : "cleared"}. The list could not be refreshed.`, [["Retry", () => refresh()]]);
  box.disabled = false;
  if (focused) (list.querySelector(`[data-life][data-slug="${slug}"]`) || box).focus();
}

document.addEventListener("click", (e) => {
  const b = e.target.closest("button[data-act]");
  if (b && !b.disabled) perform(b);
});

document.addEventListener("change", (e) => {
  if (e.target.matches("[data-life]")) setActive(e.target);
});

let reorder = () => {};

function sorting() {
  if (view !== "home") return;
  const read = (k, f) => { try { return JSON.parse(localStorage.getItem(k) || "null") || f; } catch (e) { return f; } };
  const write = (k, v) => { try { localStorage.setItem(k, JSON.stringify(v)); return true; } catch (e) { return false; } };
  const rows = () => [...list.querySelectorAll("li.row")];
  let sort = read(SORT_KEY, {});
  if (!Object.hasOwn(FIRST, sort.key) || ![1, -1].includes(sort.dir)) sort = { key: "at", dir: -1 };
  const value = (r, k) => (k === "kind" ? r.dataset.kind : Number(r.dataset[k]));
  const compare = (a, b) => {
    const x = value(a, sort.key), y = value(b, sort.key);
    return (x < y ? -1 : x > y ? 1 : 0) * sort.dir || Number(b.dataset.at) - Number(a.dataset.at);
  };
  const order = reorder = () => {
    list.append(...rows().sort(compare));
    for (const head of document.querySelectorAll(".sort")) {
      const on = head.dataset.sort === sort.key;
      head.parentElement.setAttribute("aria-sort", on ? (sort.dir > 0 ? "ascending" : "descending") : "none");
      if (on) head.dataset.dir = sort.dir > 0 ? "asc" : "desc";
      else delete head.dataset.dir;
      head.querySelector("i").textContent = on ? (sort.dir > 0 ? "▲" : "▼") : "↕";
    }
  };
  order();
  document.addEventListener("click", (e) => {
    const b = e.target.closest(".sort");
    if (!b || e.target.closest(".col-grip")) return;
    const k = b.dataset.sort;
    sort = sort.key === k ? { key: k, dir: -sort.dir } : { key: k, dir: FIRST[k] };
    write(SORT_KEY, sort);
    order();
  });
}

const COLUMN_MIN = 40, COLUMN_STEP = 16;
let layout = {}, layoutSave = 0;

function heads() {
  return [...document.querySelectorAll(".row.head > *")];
}

function applyColumns() {
  const widths = (layout.columns || {})[view], cells = heads(), panel = document.querySelector(".panel");
  const sized = Array.isArray(widths) && widths.length === cells.length;
  panel.classList.toggle("sized-cols", sized);
  if (sized) panel.style.setProperty("--cols", widths.map((w) => `${w}px`).join(" "));
  else panel.style.removeProperty("--cols");
}

function setColumns(widths) {
  layout = { ...layout, columns: { ...(layout.columns || {}), [view]: widths.map((w) => Math.round(w)) } };
  applyColumns();
  clearTimeout(layoutSave);
  layoutSave = setTimeout(() => { writeLayout(layout).catch(() => {}); }, 300);
}

function columns() {
  const cells = heads();
  cells.forEach((cell, i) => {
    if (i === cells.length - 1) return;
    const grip = h("span", { class: "col-grip", tabindex: "0", role: "separator", "aria-orientation": "vertical", "aria-label": `Resize the ${cell.textContent.replace(/[↕▲▼]/g, "").trim() || "first"} column` });
    cell.append(grip);
  });
  const measured = () => getComputedStyle(document.querySelector(".row.head")).gridTemplateColumns.split(" ").map(parseFloat);
  document.addEventListener("pointerdown", (ev) => {
    const grip = ev.target.closest(".col-grip");
    if (!grip || ev.button !== 0) return;
    ev.preventDefault();
    const index = heads().indexOf(grip.parentElement), start = measured(), x0 = ev.clientX;
    grip.setPointerCapture(ev.pointerId);
    grip.classList.add("dragging");
    const move = (e) => setColumns(start.map((w, i) => (i === index ? Math.max(COLUMN_MIN, w + e.clientX - x0) : w)));
    grip.addEventListener("pointermove", move);
    grip.addEventListener("lostpointercapture", () => { grip.removeEventListener("pointermove", move); grip.classList.remove("dragging"); }, { once: true });
  });
  document.addEventListener("keydown", (ev) => {
    const grip = ev.target.closest && ev.target.closest(".col-grip");
    const step = grip && { ArrowLeft: -COLUMN_STEP, ArrowRight: COLUMN_STEP }[ev.key];
    if (!step) return;
    ev.preventDefault();
    const index = heads().indexOf(grip.parentElement);
    setColumns(measured().map((w, i) => (i === index ? Math.max(COLUMN_MIN, w + step * (ev.shiftKey ? 4 : 1)) : w)));
  });
  readLayout()
    .then((r) => (r.ok ? r.json() : {}))
    .then((saved) => { if (!layoutSave) { layout = saved.data || {}; applyColumns(); } })
    .catch(() => {})
    .finally(() => { document.documentElement.dataset.layout = "ready"; });
}

function emptyState() {
  const cell = h("span", { role: "cell", "aria-colspan": String(HEADS[view].length) });
  if (view === "bin") cell.append("The bin is empty. Deleted ledgers stay here for 30 days. Restore returns a ledger to HOME and leaves its swarm stopped. ",
    h("a", { href: "/", text: "Go to HOME" }));
  else if (view === "archive") cell.append("The archive is empty. A ledger without the Active check comes here from HOME, and so does one that stays paused for long. ",
    h("a", { href: "/", text: "Go to HOME" }));
  else cell.append("No ledgers yet. Create one from a content file: ", h("code", { text: "agentihooks ledger new --content content.json" }));
  return h("li", { class: "empty", role: "row" }, cell);
}

const ROWS = { home: homeRow, archive: archiveRow, bin: binRow };
let shown = new Map();

function counted(place, count) {
  const fab = document.getElementById(`${place}-fab`);
  fab.querySelector(".count")?.remove();
  if (count) fab.append(h("span", { class: "count", text: String(count) }));
}

async function refresh(announce = true) {
  try {
    const [rows, ...counts] = await Promise.all([collection(LISTS[view]), ...["archive", "bin"].filter((place) => place !== view)
      .map((place) => collection(LISTS[place]).then((found) => [place, found.length], () => [place, 0]))]);
    shown = new Map(rows.map((s) => [s.slug, s]));
    list.replaceChildren(...rows.map((s) => ROWS[view](s, Date.now())));
    if (!rows.length) list.append(emptyState());
    if (view !== "home") {
      document.getElementById("total").textContent = `${rows.length} ledger${rows.length === 1 ? "" : "s"}`;
      counted(view, rows.length);
    }
    for (const [place, count] of counts) counted(place, count);
    rule();
    reorder();
    if (announce) notice("");
    return true;
  } catch (error) {
    if (announce) notice("The ledger list could not be loaded. Check your connection and try again.", [["Retry", () => refresh()]]);
    return false;
  }
}

function rule() {
  document.getElementById("life-rule").textContent = shown.size ? lifeRule(view, tips) : "";
}

async function start() {
  shell();
  loadTips().then((read) => { tips = read; rule(); });
  sorting();
  columns();
  await refresh();
}

start();
