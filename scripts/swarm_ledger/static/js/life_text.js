const MINUTE = 60000, HOUR = 60 * MINUTE;
const NEXT = { home: "archive", archive: "to the bin", trash: "deleted" };

export function within(ms) {
  const minutes = Math.max(0, Math.ceil(ms / MINUTE)), hours = Math.round(minutes / 60);
  if (!minutes) return "now";
  if (minutes < 60) return `in ${minutes} min`;
  return hours < 48 ? `in ${hours} h` : `in ${Math.round(hours / 24)} d`;
}

export function lifeText(life, place, now) {
  return life.leaves_at ? `${NEXT[place]} ${within(life.leaves_at - now)}` : "";
}

export function leavesSoon(life, now) {
  return !!life.leaves_at && life.leaves_at - now < HOUR;
}
