import { $, noticeTime } from "./dom.js";
import { cells, idCell } from "./swarm.js";

function bySlot(hives) {
  const slots = new Map();
  for (const row of hives.flatMap((hive) => hive.master_logins || [])) {
    if (!row.ends && !row.tried) continue;
    const key = `${row.slot} ${row.account}`;
    const held = slots.get(key) || { slot: row.slot, account: row.account, ends: 0, tried: 0, result: "" };
    held.ends = Math.max(held.ends, row.ends || 0);
    if (row.tried > held.tried) Object.assign(held, { tried: row.tried, result: row.result });
    slots.set(key, held);
  }
  return [...slots.values()].sort((a, b) => a.slot - b.slot || (a.account < b.account ? -1 : 1));
}

export function renderLogins(hives) {
  const rows = bySlot(hives);
  $("logins-table").hidden = !rows.length;
  $("swarm-logins").replaceChildren(...rows.map((row) => cells(row.slot, idCell(row.account), row.ends ? noticeTime(row.ends) : "",
    row.tried ? noticeTime(row.tried) : "", row.result && idCell(row.result))));
}
