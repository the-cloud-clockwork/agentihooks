import { readMonitor } from "../js/api.js";

const EVERY_MS = 10000;
const SOON_MS = 3000;
const OLD_MS = 30000;
const GIB = 1024;
const ROWS = [
  ["swarms", "Swarms"], ["master", "Master Quota", "stack"],
  ["agents", "Agents"], ["claude", "Claude", "sub"], ["codex", "Codex", "sub end"],
  ["hives", "Hives"], ["cpu", "CPU", "gauge"], ["memory", "Memory", "gauge"],
];

function h(tag, attrs, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) el.setAttribute(k, v);
  el.append(...kids);
  return el;
}

function share(used, total) {
  return total > 0 ? Math.min(used / total, 1) : 0;
}

function level(part) {
  return part >= 0.9 ? "high" : part >= 0.75 ? "warm" : "ok";
}

function gauge(row, detail, part) {
  row.querySelector("dd").textContent = `${Math.round(part * 100)}%`;
  row.querySelector(".detail").textContent = detail;
  row.style.setProperty("--part", part.toFixed(3));
  row.dataset.level = level(part);
  row.querySelector(".bar").setAttribute("aria-valuenow", String(Math.round(part * 100)));
}

function besideStarting(dd, count, word) {
  if (count) dd.append(" ", h("span", { class: "starting", "data-tip": `${count} starting` }, `+${count}${word}`));
}

function paint(box, d) {
  const cell = (key) => box.querySelector(`[data-key="${key}"]`);
  const set = (key, text) => { cell(key).querySelector("dd").textContent = text; };
  set("agents", String(d.agents.total));
  besideStarting(cell("agents").querySelector("dd"), d.agents.starting, " starting");
  set("claude", String(d.agents.claude));
  set("codex", String(d.agents.codex));
  set("hives", String(d.hives.live));
  subRows(cell("hives"), "hive", d.hives.rows.map((row) => [row.name, String(row.agents), row.starting]));
  const masters = d.masters || [];
  const only = masters.length === 1 ? masters[0].quota : "";
  set("master", only || (masters.length ? `${masters.length} swarms` : "none"));
  cell("master").querySelector("dd").title = only;
  subRows(cell("master"), "master", masters.length > 1 ? masters.map((row) => [row.swarm, row.quota]) : [], "stack");
  cell("agents").title = `Sessions running on ${d.agents.of} hive${d.agents.of === 1 ? "" : "s"}`;
  set("swarms", `${d.swarms.running} running`);
  cell("swarms").dataset.on = d.swarms.running ? "yes" : "no";
  gauge(cell("cpu"), `${d.cpu.used.toFixed(1)} of ${d.cpu.cores} cores`, share(d.cpu.used, d.cpu.cores));
  const gb = (mb) => (mb / GIB).toFixed(1);
  gauge(cell("memory"), `${gb(d.memory.used_mb)} of ${gb(d.memory.total_mb)} GB`, share(d.memory.used_mb, d.memory.total_mb));
  const partial = d.hives.measured < d.hives.live;
  cell("cpu").title = cell("memory").title = partial
    ? `${d.hives.measured} of ${d.hives.live} hives reported their load; the rest are not counted`
    : `Summed across ${d.hives.live} live hive${d.hives.live === 1 ? "" : "s"}, five minute load`;
}

function subRows(head, key, rows, kind) {
  for (const old of head.parentElement.querySelectorAll(`.fm[data-${key}]`)) old.remove();
  const made = rows.map(([name, value, starting], i) => {
    const el = h("div", { class: `fm sub${kind ? ` ${kind}` : ""}${i === rows.length - 1 ? " end" : ""}`, [`data-${key}`]: name },
      h("dt", {}, name), h("dd", kind ? { title: value } : {}, value));
    besideStarting(el.querySelector("dd"), starting, "");
    return el;
  });
  head.after(...made);
}

export function monitor() {
  const list = h("dl", {});
  for (const [key, label, kind] of ROWS) {
    const row = h("div", { class: `fm${kind ? ` ${kind}` : ""}`, "data-key": key }, h("dt", {}, label), h("dd", {}, "—"));
    if (kind === "gauge") row.append(h("span", { class: "detail" }, "—"), h("span", { class: "bar", role: "meter", "aria-label": `${label} in use`, "aria-valuemin": "0", "aria-valuemax": "100" }));
    list.append(row);
  }
  const box = h("aside", { class: "monitor", "aria-labelledby": "monitor-title" },
    h("div", { class: "monitor-head" }, h("h2", { id: "monitor-title" }, "Resource Monitor")), list);
  let next;
  const again = (ms) => { clearTimeout(next); next = setTimeout(read, ms); };
  const read = async () => {
    again(EVERY_MS);
    try {
      const resp = await readMonitor();
      if (!resp.ok) throw new Error(String(resp.status));
      const { data, age_ms: age } = await resp.json();
      paint(box, data);
      box.dataset.stale = age > OLD_MS ? "yes" : "no";
      box.dataset.tip = age > OLD_MS ? `These figures were read ${Math.round(age / 1000)} seconds ago` : "";
    } catch (error) {
      box.dataset.stale = "yes";
      box.dataset.tip = `The resources could not be read (${error.message}); the figures are the last ones read`;
    }
    if (box.dataset.stale === "yes") again(SOON_MS);
  };
  read();
  return box;
}
