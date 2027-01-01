import { LS_KEY } from "./config.js";
import { checks, doc, ops } from "./sync.js";
import { PAGE_SIZE } from "./pages.js";

export const tips = {};

export const app = {

};

export function sourceOf(item) {
  return (withDefaults.sources && withDefaults.sources.get(item)) || item;
}

function entries(list) {
  if (!Array.isArray(list)) return [];
  const kept = (entries.kept ||= new WeakMap());
  if (!kept.has(list)) kept.set(list, list.filter((e) => e && typeof e === "object" && typeof e.id === "string"));
  return kept.get(list);
}

function rowMarks(d) {
  return Object.fromEntries(["held"].map((name) => {
    const previous = d.marks?.[name];
    const marked = new Set((Array.isArray(previous) ? previous : []).filter((key) => typeof key === "string"));
    for (const kind of ["plans", "phases", "slices", "tasks"]) for (const row of entries(d[kind])) {
      if (typeof row.marks?.[name] === "boolean") marked[row.marks[name] ? "add" : "delete"](`${kind}/${row.id}`);
    }
    return [name, [...marked]];
  }));
}

export function withDefaults(d) {
  d = d && typeof d === "object" ? d : {};
  const sources = (withDefaults.sources ||= new WeakMap());
  const list = (name, fields, threads) => (Array.isArray(d[name]) ? d[name] : []).map((i) => {
    const item = { ...i };
    for (const f of fields) if (item[f] === undefined && !["depends_on", "release", "swarm_lane"].includes(f)) item[f] = f === "done" || f === "out_of_scope" ? false : "";
    for (const t of threads) item[t] = entries(item[t]);
    sources.set(item, i);
    return item;
  });
  const notes = entries(d.notes).map((n) => ({ ...n, comments: entries(n.comments) }));
  sources.set(notes, d.notes);
  return {
    title: d.title || "", overview: d.overview || "", orchestrator: d.orchestrator || "", notes, chat: entries(d.chat),
    sources: Array.isArray(d.sources) ? d.sources : [],
    time_left_minutes: Number.isInteger(d.time_left_minutes) && d.time_left_minutes >= 0 ? d.time_left_minutes : null,
    closed_at: Number.isInteger(d.closed_at) ? d.closed_at : null,
    priorities: (Array.isArray(d.priorities) ? d.priorities : []).filter((p) => p && typeof p.id === "string" && typeof p.item === "string"),
    notifications: (Array.isArray(d.notifications) ? d.notifications : []).filter((n) => n && typeof n.id === "string" && typeof n.item === "string"),
    alerts: (Array.isArray(d.alerts) ? d.alerts : []).filter((a) => a && typeof a.id === "string" && typeof a.text === "string"),
    artifacts: (Array.isArray(d.artifacts) ? d.artifacts : []).filter((a) => a && typeof a.id === "string" && a.file && typeof a.file.id === "string"),
    artifact_trash: (Array.isArray(d.artifact_trash) ? d.artifact_trash : []).filter((a) => a && typeof a.id === "string" && a.file && typeof a.file.id === "string"),
    plans: entries(d.plans), slices: entries(d.slices), closed: (d._meta && d._meta.closed) || d.closed || {},
    freezes: entries(d.freezes).filter((r) => r.verb === "focus" && typeof r.target === "string"),
    phase_status: d.phase_status && typeof d.phase_status === "object" ? d.phase_status : {}, pending: {},
    marks: rowMarks(d),
    phases: list("phases", ["title", "description", "done", "out_of_scope", "depends_on", "release", "swarm_lane"], ["comments"]),
    questions: list("questions", ["text", "out_of_scope"], ["answers", "comments"]),
    followups: list("followups", ["text", "done", "out_of_scope"], ["comments"]),
    tasks: list("tasks", ["title", "description", "phase", "lane", "state", "claimed_by", "issue_url", "pr_url", "plan_url", "done", "out_of_scope", "rank", "swarm_lane"], ["comments"]),
  };
}

export function itemOf(d, list, id) { return d[list].find((i) => i.id === id); }

function threadOf(d, path) {
  if (path === "notes" || path === "chat") return (d[path] = [...d[path]]);
  const [list, id, name] = path.split("/");
  const item = itemOf(d, list, id);
  return item && Array.isArray(item[name]) ? (item[name] = [...item[name]]) : null;
}

function pendingKey(op) {
  if (["verdict", "task_rank", "swarm_lane_set"].includes(op.op)) return op.item;
  if (["alert_claim", "alert_close"].includes(op.op)) return `alerts/${op.target}`;
  if (["artifact_delete", "artifact_restore"].includes(op.op)) return `artifacts/${op.target}`;
  if (op.op === "priority_clear") return `priorities/${op.target}`;
  return "";
}

export function pendingOf(d, key) {
  return d.pending[key] || null;
}

export function settlePending(d, sent) {
  const settled = sent.map(pendingKey).filter((key, i) => key && d.pending[key] && d.pending[key].id === sent[i].id);
  for (const key of settled) delete d.pending[key];
  return settled.length > 0;
}

export function applyOp(d, op) {
  if (op.op === "sync" || op.op === "stats_sync") return;
  const key = pendingKey(op);
  if (key) d.pending[key] = op;
  if (op.op === "verdict") {
    const [list, id] = op.item.split("/");
    const item = itemOf(d, list, id);
    if (item && !item.comments.some((e) => e.id === op.id)) item.comments = [...item.comments, { id: op.id, by: "operator", at: Date.now(), text: op.verdict, sending: true }];
    return;
  }
  if (key) return;
  if (op.op === "title_set") {
    d.title = op.text.trim();
    return;
  }
  if (op.op === "notification_clear") {
    d.notifications = op.target === "all" ? [] : d.notifications.filter((n) => n.id !== op.target);
    return;
  }
  const thread = threadOf(d, op.thread);
  if (!thread) return;
  const entry = thread.find((e) => e.id === op.id);
  if (op.op === "add" && !entry) thread.push({ id: op.id, by: "operator", at: Date.now(), text: op.text, sending: true, ...(op.thread === "notes" ? { comments: [] } : {}), ...(op.attachments ? { attachments: op.attachments } : {}) });
  else if (op.op === "edit" && entry) Object.assign(entry, { text: op.text, edited_at: Date.now(), sending: true });
  else if (op.op === "delete" && entry) Object.assign(entry, { deleted: true, text: "" });
  else if (op.op === "clear") thread.length = 0;
}

export function applyChecks(d) {
  for (const [path, c] of Object.entries(checks)) {
    const [list, id, field] = path.split("/");
    const item = itemOf(d, list, id);
    if (item) setState(item, field, c.value);
  }
}

export function setState(item, field, value) {
  item[field] = value;
  const other = field === "done" ? "out_of_scope" : "done";
  if (value && other in item) item[other] = false;
}

let cacheWorker = null;
let cacheVersion = 0;
let cacheTimer = 0;
const CACHE_WAIT_MS = 2000;

export function lsRead() {
  try {
    const saved = JSON.parse(localStorage.getItem(LS_KEY) || "null");
    const pending = JSON.parse(localStorage.getItem(`${LS_KEY}:pending`) || "null");
    return pending ? { ...saved, ...pending } : saved;
  } catch (e) { return null; }
}

function cacheFits(value) {
  const pending = [value];
  let chars = 0;
  while (pending.length) {
    const item = pending.pop();
    if (typeof item === "string") chars += item.length;
    else if (item && typeof item === "object") pending.push(...Object.values(item));
    if (chars > 2621440) return false;
  }
  return true;
}

export function lsWrite() {
  try {
    localStorage.setItem(`${LS_KEY}:pending`, JSON.stringify({ ops, checks, at: Date.now() }));
  } catch (e) {
    return false;
  }
  if (!cacheTimer) cacheTimer = setTimeout(() => { cacheTimer = 0; writeCache(); }, CACHE_WAIT_MS);
  return true;
}

function firstScreen(d) {
  const page = (items) => {
    const { live, done } = workOrder(items);
    return [...live.slice(0, PAGE_SIZE), ...done.slice(0, PAGE_SIZE).reverse()];
  };
  return { ...d, tasks: page(d.tasks), followups: page(d.followups) };
}

function writeCache() {
  try {
    const at = Date.now();
    const value = { doc: firstScreen(doc), ops, checks, at };
    cacheVersion++;
    if (!cacheFits(value)) return false;
    if (!cacheWorker) {
      const main = document.querySelector("script[type=module]").src;
      cacheWorker = new Worker(new URL("cache_worker.js", main));
      cacheWorker.onmessage = ({ data }) => {
        if (data.version !== cacheVersion) return false;
        try { localStorage.setItem(LS_KEY, data.value); return true; } catch (e) { return false; }
      };
    }
    cacheWorker.postMessage({ version: cacheVersion, value });
    return true;
  } catch (e) {
    return false;
  }
}

export function hiddenDone(doc, list) {
  return new Set(((doc.closed || {})[list] || {}).ids || []);
}

export function taskRanks() {
  return ["urgent", "high", "normal", "low"];
}

export function taskRank(item) {
  return taskRanks().includes(item.rank) ? item.rank : "normal";
}

export function swarmLane(item, phases) {
  return item.swarm_lane || (item.marks || {}).lane || (phases.find((p) => p.id === item.phase) || {}).swarm_lane || 1;
}

export function workOrder(items) {
  const live = items.filter((i) => !i.deleted && !i.done && i.state !== "done");
  const done = items.filter((i) => !i.deleted && (i.done || i.state === "done"));
  const states = { pr: 0, claimed: 1, open: 2, blocked: 3 };
  const ranks = taskRanks();
  const weight = new Map(live.map((i) => [i, (states[i.state || "open"] ?? 4) * ranks.length + ranks.indexOf(taskRank(i))]));
  live.sort((a, b) => weight.get(a) - weight.get(b));
  return { live, done: done.reverse() };
}

export function inScope(list) { return list.filter((i) => !i.out_of_scope); }

export function itemState(list, i) {
  if (!["phases", "tasks", "questions", "followups"].includes(list)) return undefined;
  if (i.out_of_scope) return "out";
  const done = list === "questions" ? (i.answers || []).some((a) => !a.deleted) : !!i.done;
  return done ? "done" : "open";
}

export function taskBlockers(task, tasks) {
  if ((task.state || "open") !== "open") return "";
  const indexes = (taskBlockers.indexes ||= new WeakMap());
  let byId = indexes.get(tasks);
  if (!byId) indexes.set(tasks, (byId = new Map(tasks.map((t) => [t.id, t]))));
  const title = (id) => (byId.has(id) ? byId.get(id).title : `task ${id}`);
  const refuted = ["code", "ci", "ops", "tune"].includes(task.kind || "code") ? (task.depends_on || []).filter((id) => {
    const cause = byId.get(id);
    return cause?.state === "done" && String(cause.proof?.refuted || "").trim();
  }) : [];
  if (refuted.length) return `Waiting on ${refuted.map(title).join(", and ")}, closed as refuted`;
  const kind = task.kind || "code";
  const proves = ["ops", "tune"].includes(kind) || (["code", "ci"].includes(kind) && task.contract?.after === "yes");
  const landed = (dep) => dep.awaiting === "fresh" && ["open", "pr"].includes(dep.state) && !!dep.pr_url && !String(dep.proof?.refuted || "").trim();
  const finished = (dep) => dep.state === "done" || (landed(dep) && !proves);
  const unfinished = (ids) => (ids || []).filter((id) => !finished(byId.get(id) || {}));
  const done = (ids) => ids.map((id) => `${title(id)} is done`).join(", and ");
  const parked = unfinished(task.parked_on);
  if (parked.length) return `Parked on ${task.branch ? `branch ${task.branch}` : "its branch"} until ${done(parked)}`;
  const open = unfinished(task.depends_on);
  const held = open.filter((id) => !(["claimed", "pr"].includes((byId.get(id) || {}).state) && !landed(byId.get(id)) && byId.get(id).branch));
  if (held.length) return `Waiting until ${done(held)}`;
  return open.length ? `Ready to start on ${open.map((id) => `branch ${byId.get(id).branch} of ${title(id)}`).join(", and ")}` : "";
}
