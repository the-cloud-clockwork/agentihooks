const MINUTE = 60000, HOUR = 60 * MINUTE, DAY = 24 * HOUR;
const NEXT = { home: "archive", archive: "to the bin", trash: "deleted" };

export function within(ms) {
  const minutes = Math.max(0, Math.ceil(ms / MINUTE)), hours = Math.round(minutes / 60);
  if (!minutes) return "now";
  if (minutes < 60) return `in ${minutes} min`;
  return hours < 48 ? `in ${hours} h` : `in ${Math.round(hours / 24)} d`;
}

export function lifeText(life, place, now) {
  if (life.leaves_at) return `${NEXT[place]} ${within(life.leaves_at - now)}`;
  return life.active ? "stays: active" : "not active";
}

export function leavesSoon(life, now) {
  return !!life.leaves_at && life.leaves_at - now < HOUR;
}

export function clearWarning(life, where, now, values) {
  const v = values || {}, archived = where === "archive";
  const since = archived ? life.archived_at : life.created_at, time = archived ? v.archive_days * DAY : v.home_hours * HOUR;
  if (now - since < time) return "";
  return archived ? `Clear the Active check? This ledger has been in the archive for${v.archive_days ? ` more than ${v.archive_days} days` : " long"}, so it goes to the bin within a minute.`
    : `Clear the Active check? This ledger is${v.home_hours ? ` more than ${v.home_hours} hours` : ""} old, so it can go to the archive within a minute, and its swarm stops.`;
}

function after(count, unit) {
  return count ? ` after ${count} ${unit}` : "";
}

function paused(values, rest) {
  return values.paused_days ? ` until it has been ${rest} for ${values.paused_days} days` : "";
}

export function lifeRule(place, values) {
  const v = values || {};
  if (place === "bin") return `Everything here is deleted for good${after(v.bin_days, "days")}. Restore brings a ledger back to HOME.`;
  if (place === "archive") return `Without the Active check a ledger goes to the bin${after(v.archive_days, "days")}. With it, the ledger stays here until you move it.`;
  return `Check Active and a ledger stays here${paused(v, "paused or untouched")}. Without the check it goes to the archive${after(v.home_hours, "hours")} and its swarm stops.`;
}

export function swarmRule(place, values) {
  const v = values || {};
  if (place === "trash") return `In the bin: deleted for good${after(v.bin_days, "days")}. Restore it from the bin on HOME.`;
  if (place === "archive") return `In the archive. Checked, this swarm stays there. Unchecked, it goes to the bin${after(v.archive_days, "days")}.`;
  return `Checked, this swarm stays${paused(v, "paused")}. Unchecked, it goes to the archive${after(v.home_hours, "hours")} and stops.`;
}
