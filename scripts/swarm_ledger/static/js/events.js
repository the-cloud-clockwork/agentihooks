import { RETRY_MS } from "./config.js";
import { openEvents, readSwarm } from "./api.js";
import { applyPatch } from "./patch.js";
import { disconnected, resume } from "./sync.js";
import { receiveChange, receiveOpen, receiveSnapshot } from "./seed.js";
import { receiveSwarm, swarmLost } from "./swarm.js";
import { loadOrders } from "./orders.js";

let eventCursor = null;
let snapshot = null;
const latest = { swarm: null };

function swarmFrame(status) {
  if (!status) return receiveSwarm(null);
  latest.swarm = { ...latest.swarm, ...status };
  receiveSwarm(latest.swarm);
}

function onStreamEvent(name, data) {
  let changed = name === "snapshot" || name === "ledger" || name === "swarm";
  if (name === "open") {
    if ("swarm" in data) swarmFrame(data.swarm);
    changed = receiveOpen(data.rev) || "swarm" in data;
  } else if (name === "snapshot") {
    if (data.swarm) swarmFrame(data.swarm);
    if (data.ledger) receiveSnapshot(data.ledger);
  } else if (name === "ledger") {
    receiveChange(data);
  } else if (name === "swarm") {
    const patched = applyPatch(latest.swarm, data.patch);
    if ("v" in data.patch) swarmFrame(patched);
    else {
      if (patched) latest.swarm = patched;
      receiveSwarm(patched);
    }
  } else if (name === "heartbeat") {
    resume();
  }
  if (changed) loadOrders();
}

export async function loadSwarm() {
  const resp = await readSwarm();
  if (!resp.ok) return;
  const reply = await resp.json();
  const status = { ...reply.data };
  for (const name of reply.collections || []) {
    status[name] = [];
    let cursor = null;
    do {
      const page = await readSwarm(name, cursor);
      if (!page.ok) return;
      const rows = await page.json();
      status[name].push(...rows.data);
      cursor = rows.next_cursor;
    } while (cursor);
  }
  if (latest.swarm === null) receiveSwarm(status);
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
    if ((name === "snapshot" || name === "open") && raw === snapshot) resume();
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
      swarmLost(error.message || "ledger server unreachable");
    }
    await new Promise((done) => setTimeout(done, RETRY_MS[Math.min(failures, RETRY_MS.length - 1)]));
  }
}
