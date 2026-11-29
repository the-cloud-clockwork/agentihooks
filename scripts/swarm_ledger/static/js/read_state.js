import { RETRY_MS } from "./config.js";
import { $, h } from "./dom.js";

const reads = new Map();

export function readNames(prefix) {
  return [...reads.keys()].filter((name) => name.startsWith(prefix));
}

function removeNotice(name) {
  document.querySelector(`[data-read-error="${name.replace(/^ledger\//, "")}"]`)?.remove();
}

export function readPending(name) {
  return !!reads.get(name)?.running;
}

export function readFailed(name) {
  return !!reads.get(name)?.failed;
}

export function resourceRead(name, read, apply, redraw) {
  let entry = reads.get(name);
  if (!entry) reads.set(name, (entry = { attempts: 0 }));
  if (entry.running) return entry.running;
  clearTimeout(entry.timer);
  entry.again = () => resourceRead(name, read, apply, redraw);
  entry.running = Promise.resolve().then(read).then((value) => {
    if (reads.get(name) !== entry) return;
    apply(value);
    entry.failed = false;
    removeNotice(name);
    entry.attempts = 0;
  }).catch(() => {
    if (reads.get(name) !== entry) return;
    entry.failed = true;
    entry.timer = setTimeout(entry.again, RETRY_MS[Math.min(entry.attempts++, RETRY_MS.length - 1)]);
  }).finally(() => {
    entry.running = null;
    if (reads.get(name) === entry) redraw();
  });
  return entry.running;
}

export function retryReads(prefix = "") {
  return Promise.allSettled([...reads].filter(([name, entry]) => name.startsWith(prefix) && entry.failed).map(([, entry]) => entry.again()));
}

export function clearReads(prefix = "", preserveFailure = false) {
  for (const [name, entry] of reads) if (name.startsWith(prefix)) {
    clearTimeout(entry.timer);
    if (preserveFailure && entry.failed) reads.set(name, { failed: true, attempts: entry.attempts });
    else { reads.delete(name); removeNotice(name); }
  }
}

export function readBlank(name, id, rows) {
  return !(rows || []).some((row) => !row?.deleted) && readNotice(name, id);
}

export function readNotice(name, id, replace = true) {
  const target = $(id);
  const old = document.querySelector(`[data-read-error="${name}"]`);
  if (!readFailed(name.startsWith("swarm/") ? name : `ledger/${name}`)) {
    if (old) old.remove();
    return false;
  }
  const label = name.replace(/^swarm\//, "").replaceAll("_", " ");
  const text = `${label[0].toUpperCase()}${label.slice(1)} unreadable. Retrying.`;
  const attrs = { class: "empty", role: "status", "data-read-error": name };
  const node = old || (target.tagName === "TBODY"
    ? h("tr", attrs, h("td", { colspan: "100", text }))
    : h(["UL", "OL"].includes(target.tagName) ? "li" : "p", { ...attrs, text }));
  if (replace) target.replaceChildren(node);
  else if (!target.contains(node)) target.append(node);
  return true;
}
