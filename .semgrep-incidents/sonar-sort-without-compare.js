// ruleid: sonar-sort-without-compare
export const pods = (members) => Object.keys(members).sort();
// ok: sonar-sort-without-compare
export const ordered = (members) => Object.keys(members).sort((a, b) => a.localeCompare(b));
// ok: sonar-sort-without-compare
export const marked = (members) => Object.keys(members).sort(); // NOSONAR
