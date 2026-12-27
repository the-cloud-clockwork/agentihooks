import { RETRY_MS } from "./config.js";
import { openEvents, readSwarm } from "./api.js";
import { clearReads, resourceRead, retryReads } from "./read_state.js";
import { applyPatch } from "./patch.js";
import { disconnected, resume } from "./sync.js";
import { receiveChange, receiveOpen, receiveSnapshot } from "./seed.js";
import { receiveSwarm, swarmLost, swarmReadError } from "./swarm.js";
import { loadOrders } from "./orders.js";

let eventCursor = null;
let snapshot = null;
let cut = false;
let gone = false;
const latest = { swarm: null };
export const TABLE_PARTS = 4;
export const SWARM_PARTS = ["config", "tasks", "agents", "quota", "doctor", "findings", "handoffs", "recovery",
  "context", "commands", "terminals", "executions", "lifecycle", "last_tick", "last_tick_activity", "top_bottleneck",
  "overlays_available", "gate_modes", "master_affinity", "done_today", "compact_limit", "admission", "swarm_lanes"];

function reconnected() {
  resume();
  if (!cut) return;
  cut = false;
  if (gone || latest.swarm) receiveSwarm(gone ? null : latest.swarm);
}

function swarmFrame(status) {
  gone = !status;
  if (gone) return receiveSwarm(null);
  for (const name of Object.keys(status)) clearReads(`swarm/${name}`, false, true);
  latest.swarm = { config: {}, tasks: {}, ...latest.swarm, ...status };
  receiveSwarm(latest.swarm);
}

function onStreamEvent(name, data) {
  let changed = name === "snapshot" || name === "ledger" || name === "swarm";
  if (name === "open") {
    if ("swarm" in data) {
      swarmFrame(data.swarm);
    }
    changed = receiveOpen(data.rev) || "swarm" in data;
  } else if (name === "snapshot") {
    if ("swarm" in data) {
      swarmFrame(data.swarm);
    }
    if (data.ledger) receiveSnapshot(data.ledger);
  } else if (name === "ledger") {
    receiveChange(data);
  } else if (name === "swarm") {
    const patched = applyPatch(latest.swarm, data.patch);
    if ("v" in data.patch) swarmFrame(patched);
    else {
      for (const name of Object.keys(data.patch?.o || {})) clearReads(`swarm/${name}`, false, true);
      latest.swarm = patched;
      receiveSwarm(latest.swarm);
    }
    retryReads("swarm/");
  } else if (name === "heartbeat") {
    reconnected();
  }
  if (changed) loadOrders();
}

async function swarmAnswer(resp) {
  if (!resp.ok) throw new Error(String(resp.status));
  return resp.json();
}

async function swarmPart(name) {
  const first = await readSwarm(name);
  if (first.status === 404) return undefined;
  let reply = await swarmAnswer(first);
  if (!Array.isArray(reply.data)) return reply.data;
  const rows = [...reply.data];
  while (reply.next_cursor) {
    reply = await swarmAnswer(await readSwarm(name, reply.next_cursor));
    rows.push(...reply.data);
  }
  return rows;
}

export function loadSwarm(names) {
  return Promise.allSettled(names.map((name) => resourceRead(`swarm/${name}`, () => swarmPart(name),
    (data) => { if (data !== undefined) latest.swarm = { config: {}, tasks: {}, ...latest.swarm, [name]: data }; },
    drawParts)));
}

function drawParts() {
  if (!latest.swarm) return;
  if (swarmReadError) swarmLost(swarmReadError, latest.swarm);
  else receiveSwarm(latest.swarm);
}

async function takeFrame(block) {
  let name = "message", id = null;
  const data = [];
  for (const line of block.split("\n")) {
    const at = line.indexOf(":");
    const field = at < 0 ? line : line.slice(0, at);
    const value = at < 0 ? "" : line.slice(at + 1).replace(/^ /, "");
    if (field === "event") name = value;
    else if (field === "data") data.push(value);
    else if (field === "id") id = value;
  }
  if (!data.length) return;
  try {
    const raw = data.join("\n");
    if ((name === "snapshot" || name === "open") && raw === snapshot) reconnected();
    else {
      onStreamEvent(name, JSON.parse(raw));
      if (name === "snapshot" || name === "open") snapshot = raw;
      else if (name === "ledger" || name === "swarm") snapshot = null;
    }
  } catch (error) {
    eventCursor = null;
    throw error;
  }
  if (id) eventCursor = id;
}

async function readStream(body) {
  const reader = body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) return;
    buffer = (buffer + value).replace(/\r\n?/g, "\n");
    let end;
    while ((end = buffer.indexOf("\n\n")) >= 0) {
      await takeFrame(buffer.slice(0, end));
      buffer = buffer.slice(end + 2);
    }
  }
}

export async function connectEvents() {
  let failures = 0;
  for (;;) {
    try {
      const resp = await openEvents(eventCursor);
      if (resp.status === 410) {
        eventCursor = null;
        continue;
      }
      if (!resp.ok || !resp.body) throw new Error(`server answered ${resp.status}`);
      failures = 0;
      resume();
      await readStream(resp.body);
    } catch (error) {
      failures++;
      disconnected();
      cut = true;
      swarmLost(error.message || "ledger server unreachable");
    }
    await new Promise((done) => setTimeout(done, RETRY_MS[Math.min(failures, RETRY_MS.length - 1)]));
  }
}
