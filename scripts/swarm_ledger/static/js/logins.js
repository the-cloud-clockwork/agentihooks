import { $, noticeTime } from "./dom.js";
import { cells, idCell } from "./swarm.js";

function bySlot(hives) {
  const slots = new Map();
  for (const row of hives.flatMap((hive) => hive.master_logins || [])) {
    const read = row.sessions !== undefined;
    if (!row.ends && !row.tried && !read) continue;
    const key = `${row.slot} ${row.account}`;
    const held = slots.get(key) || { slot: row.slot, account: row.account, read: false, sessions: 0, ends: 0, tried: 0, result: "", waits: 0 };
    held.read = held.read || read;
    held.sessions += row.sessions || 0;
    held.waits = Math.max(held.waits, row.waits || 0);
    held.ends = Math.max(held.ends, row.ends || 0);
    if (row.tried > held.tried) Object.assign(held, { tried: row.tried, result: row.result });
    slots.set(key, held);
  }
  return [...slots.values()].sort((a, b) => a.slot - b.slot || (a.account < b.account ? -1 : 1));
}

function use(row) {
  if (!row.read) return "";
  return row.sessions ? `in use, ${row.sessions} ${row.sessions === 1 ? "session" : "sessions"}` : "in use";
}

export function renderLogins(hives) {
  const rows = bySlot(hives);
  $("logins-table").hidden = !rows.length;
  $("swarm-logins").replaceChildren(...rows.map((row) => cells(row.slot, idCell(row.account), use(row), row.ends ? noticeTime(row.ends) : "",
    row.tried ? noticeTime(row.tried) : "", row.result && idCell(row.result),
    row.waits ? noticeTime(row.waits) : "")));
}
