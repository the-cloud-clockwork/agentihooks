import { readOpen, readSection, readThread } from "./api.js";
import { afterTables, clearReads, readFailed, readPending, resourceRead, retryReads } from "./read_state.js";
import { closedRow, doc, meta, receiveLedger, resume } from "./sync.js";

const FIRST = { tasks: 20, phases: 40, followups: 50, alerts: 50, slices: 100, freezes: 100, plans: 50 };
const NEWEST = { notifications: 50 };
const PARTS = ["priorities", "questions", "notes", "chat", "artifacts", "artifact_trash", "sources", "phase_status"];
const GRAPH = ["plans", "phases", "slices", "tasks"];
const pendingSummary = new Set();
let booting = false;
let shown = false;
let generation = 0;
const versions = {};
const completing = {};
const COMPLETE = ["slices", "freezes", "plans"];
const OPEN_PAGE = 50;
const OPEN = "open";
const OUT = "out";
let held = null;
let heldRev = -1;
let newest = -1;
let eventRev = -1;
let seeding = null;
let framed = false;
let reopened = -1;
const begunAt = {};
let sections = {};
let summaryTimer = null;
const openRead = {};
const positions = {};
const loadedStates = {};
const remote = {};

async function answer(resp) {
  if (!resp.ok) throw new Error(String(resp.status));
  return resp.json();
}

function noteThreads(name, rows) {
  for (const row of rows) if (row.comments_count && !Array.isArray(row.comments)) remote[`${name}/${row.id}`] = row.comments_count;
}

async function openPage(name, offset, limit) {
  const reply = await answer(await readOpen(name, offset, limit));
  noteThreads(name, reply.data);
  return reply;
}

async function openPages(name, limit) {
  const rows = [];
  while (rows.length < limit) {
    const reply = await openPage(name, rows.length, Math.min(OPEN_PAGE, limit - rows.length));
    rows.push(...reply.data);
    if (reply.next_offset === null || reply.next_offset === undefined || !reply.data.length) break;
  }
  return { data: rows };
}

function same(older, newer) {
  if (!Array.isArray(older) || !Array.isArray(newer)) return newer;
  const before = new Map(older.map((row) => [row && row.id, row]));
  return newer.map((row) => {
    const kept = row && before.get(row.id);
    return kept && JSON.stringify(kept) === JSON.stringify(row) ? kept : row;
  });
}

function countLoaded(name, row) {
  const state = openState(name, row);
  if (!state) return;
  const bucket = loadedStates[name] || (loadedStates[name] = {});
  bucket[state] = (bucket[state] || 0) + 1;
}

function publish() {
  if (!held || (booting && shown)) return;
  receiveLedger({ ...held, _meta: { ...held._meta, partial: booting } });
  shown ||= !booting;
}

async function sectionPage(name) {
  begunAt[name] = newest;
  let reply = await answer(await readSection(name));
  if (!Array.isArray(reply.data)) return reply.data;
  const rows = [...reply.data];
  while (reply.next_offset !== null && reply.next_offset !== undefined) {
    reply = await answer(await readSection(name, reply.next_offset));
    rows.push(...reply.data);
  }
  noteThreads(name, rows);
  return rows;
}

function loadPart(name) {
  const turn = generation, version = versions[name];
  return resourceRead(`ledger/${name}`, () => sectionPage(name), (data) => {
    if (turn !== generation || version !== versions[name]) return;
    if (name === "meta") {
      sections = data.sections || {};
      const { sections: counts, _meta, ...fields } = data;
      held = { ...held, ...fields, _meta: { ..._meta, rev: Math.max(heldRev, _meta.rev) } };
      heldRev = held._meta.rev;
      newest = Math.max(newest, heldRev);
    } else held = { ...held, [name]: same(held[name], data) };
  }, () => { publish(); if (!booting) completeParts(); });
}

function loadFirst(name, limit) {
  const turn = generation, version = versions[name];
  return resourceRead(`ledger/${name}`, async () => {
    begunAt[name] = newest;
    if (!(name in NEWEST)) return openPages(name, Math.max(limit, openRead[name] || 0));
    const first = await openPage(name, 0, limit);
    return first.total > limit ? openPage(name, first.total - limit, limit) : first;
  }, (reply) => {
    if (turn !== generation || version !== versions[name]) return;
    positions[name] = new Map();
    loadedStates[name] = {};
    held = { ...held, [name]: same(held[name], placed(name, [], reply.data)) };
    openRead[name] = reply.data.length;
  }, () => { publish(); if (!booting) completeParts(); });
}

async function seedOnce() {
  await afterTables();
  generation++;
  const turn = generation;
  clearReads("ledger/", true);
  booting = true;
  held ||= { ...doc, _meta: { ...meta, rev: Math.max(0, heldRev) } };
  await Promise.allSettled([
    loadPart("meta"), ...PARTS.map(loadPart),
    ...Object.entries(FIRST).map(([name, limit]) => loadFirst(name, limit)),
    ...Object.entries(NEWEST).map(([name, limit]) => loadFirst(name, limit)),
  ]);
  if (turn !== generation) return;
  booting = false;
  publish();
  completeParts();
}

export function seed() {
  if (!seeding) seeding = seedOnce().finally(() => {
    seeding = null;
    const older = Object.keys(begunAt).filter((name) => begunAt[name] < reopened);
    reopened = -1;
    if (older.length || newest > heldRev) refreshSummary(["meta", ...older]);
  });
  return seeding;
}

function completeParts() {
  for (const name of COMPLETE) if (!completing[name] && !readFailed(`ledger/${name}`) && openLeft(name)) {
    completing[name] = resourceRead(`ledger/${name}`, () => completeOpen(name), () => {}, publish)
      .finally(() => { completing[name] = null; });
  }
}

async function completeOpen(name) {
  while (held && openLeft(name)) {
    const before = openRead[name] || 0;
    await loadOpen(name, true);
    if ((openRead[name] || 0) === before) return;
  }
  if (held) receiveLedger(held);
}

export async function loadOpen(name, quiet = false) {
  const reply = await openPage(name, openRead[name] || 0, OPEN_PAGE);
  openRead[name] = (openRead[name] || 0) + reply.data.length;
  const known = new Set((held[name] || []).map((row) => row.id));
  held = { ...held, [name]: placed(name, held[name] || [], reply.data.filter((row) => !known.has(row.id))) };
  if (!quiet) receiveLedger(held);
}

function placed(name, kept, read) {
  const at = positions[name] || (positions[name] = new Map());
  const rows = read.map(({ position, ...row }) => {
    if (Number.isInteger(position)) at.set(row.id, position);
    countLoaded(name, row);
    return row;
  });
  const order = (row) => (at.has(row.id) ? at.get(row.id) : Infinity);
  return [...kept, ...rows].sort((a, b) => order(a) - order(b));
}

function openState(name, row) {
  if (row.deleted || closedRow(name, row)) return null;
  if (row.out_of_scope) return OUT;
  return name === "tasks" ? row.state || OPEN : OPEN;
}

export function openStates(name) {
  const section = sections[name];
  if (!section) return {};
  const loaded = loadedStates[name] || {};
  return Object.fromEntries(Object.entries(section.states).map(([state, n]) => [state, Math.max(0, n - (loaded[state] || 0))]));
}

export function openLeft(name) {
  return Object.values(openStates(name)).reduce((sum, n) => sum + n, 0);
}

function refreshSummary(names = []) {
  for (const name of names) pendingSummary.add(name === "_meta" ? "meta" : name);
  clearTimeout(summaryTimer);
  summaryTimer = setTimeout(() => {
    const requested = [...pendingSummary];
    pendingSummary.clear();
    for (const name of requested) {
      if (name === "meta" || PARTS.includes(name)) loadPart(name);
      else if (name in FIRST || name in NEWEST) loadFirst(name, FIRST[name] || NEWEST[name]);
    }
    retryReads("ledger/");
  }, 300);
}

export function receiveOpen(at) {
  const later = framed;
  framed = true;
  if (at === null || at === undefined) return false;
  if (later && seeding) reopened = Math.max(reopened, at);
  newest = Math.max(newest, at);
  const behind = held !== null && at > heldRev;
  if (behind && !seeding) seed();
  return behind;
}

export function receiveSnapshot(ledger) {
  if (!ledger || !ledger._meta) return;
  generation++;
  booting = false;
  clearReads("ledger/");
  sections = {};
  held = ledger;
  shown = true;
  heldRev = ledger._meta.rev;
  eventRev = heldRev;
  newest = Math.max(newest, heldRev);
  receiveLedger(held);
  resume();
}

function changedRows(part) {
  return part.v || [...(part.u || []), ...(part.add || [])];
}

function markInputsChanged(parts, rows) {
  if (["freezes", "plans", "phases", "slices", "marks"].some((key) => key in parts)) return true;
  if (!parts.tasks) return false;
  const before = new Map((held.tasks || []).map((row) => [row.id, row]));
  const fields = ["phase", "slice", "plan", "merged_into", "state", "lane", "depends_on", "parked_on", "rank", "swarm_lane", "out_of_scope", "done", "kind"];
  return rows.tasks?.gone?.length > 0 || changedRows(parts.tasks).some((row) => {
    const previous = before.get(row.id);
    return !previous || fields.some((key) => JSON.stringify(previous[key]) !== JSON.stringify(row[key]));
  });
}

export function receiveChange(change) {
  newest = Math.max(newest, change.rev);
  const parts = (change.patch && change.patch.o) || {};
  const rows = change.rows || {};
  const touched = [...new Set([...Object.keys(parts), ...Object.keys(rows)])];
  if (eventRev >= change.rev) return;
  if (booting) {
    eventRev = change.rev;
    for (const key of touched) clearReads(`ledger/${key === "_meta" ? "meta" : key}`, true);
    refreshSummary([...touched, ...(markInputsChanged(parts, rows) ? GRAPH : [])]);
    return;
  }
  if (!held) return;
  if (heldRev >= change.rev) {
    eventRev = change.rev;
    for (const key of touched) clearReads(`ledger/${key === "_meta" ? "meta" : key}`, true);
    refreshSummary([...touched, ...(markInputsChanged(parts, rows) ? GRAPH : [])]);
    return;
  }
  if (change.from === undefined || change.from > heldRev) {
    seed();
    return;
  }
  eventRev = change.rev;
  const refreshMarks = markInputsChanged(parts, rows);
  const reload = touched.filter((key) => readFailed(`ledger/${key}`) || readPending(`ledger/${key}`));
  for (const key of touched) {
    const name = key === "_meta" ? "meta" : key;
    versions[name] = (versions[name] || 0) + 1;
    clearReads(`ledger/${name}`, true);
  }
  const next = { ...held };
  for (const [name, ids] of Object.entries(rows)) {
    const part = parts[name] || {};
    const bodies = new Map(changedRows(part).map((row) => [row.id, row]));
    const gone = new Set(ids.gone);
    const list = (held[name] || []).filter((row) => !gone.has(row.id)).map((row) => {
      const body = bodies.get(row.id);
      return body ? { ...body, ...(body.marks === undefined && row.marks ? { marks: row.marks } : {}) } : row;
    });
    const known = new Set(list.map((row) => row.id));
    const added = ids.u.filter((id) => !known.has(id) && bodies.has(id)).map((id) => bodies.get(id));
    for (const row of added) countLoaded(name, row);
    next[name] = [...list, ...added];
  }
  next._meta = { ...held._meta, rev: change.rev };
  held = next;
  heldRev = change.rev;
  receiveLedger(held);
  resume();
  refreshSummary([...Object.keys(parts).filter((key) => !(key in rows)), ...reload, ...(refreshMarks ? GRAPH : [])]);
}

export function remoteComments(key) {
  return remote[key] || 0;
}

export async function loadThread(key) {
  if (!remote[key] || !held) return;
  const [name, id] = key.split("/");
  const comments = [];
  let cursor = null;
  do {
    const reply = await answer(await readThread(key, cursor));
    comments.push(...reply.data);
    cursor = reply.next_cursor;
  } while (cursor);
  delete remote[key];
  held = { ...held, [name]: (held[name] || []).map((row) => (row.id === id ? { ...row, comments } : row)) };
  receiveLedger(held);
}
