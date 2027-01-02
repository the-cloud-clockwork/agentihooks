import { h } from "./dom.js";

export function flakeRuns(runs) {
  if (!runs?.attempts?.length) return null;
  const rows = runs.attempts.map((row) => {
    const linked = row.source === "actions" && /^https:\/\/github\.com\/[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+\/actions\/runs\/[0-9]+$/.test(row.url) && row.url.endsWith(`/${row.run}`);
    const label = row.source === "actions" ? `GitHub run ${row.run}` : `lab unit ${row.run}`;
    const run = linked ? h("a", { href: row.url, target: "_blank", rel: "noopener noreferrer", text: label }) : h("span", { text: label });
    return h("div", { class: "entry-body", role: "listitem" }, run, ` · time: ${row.at} · message: ${row.message}`);
  });
  if (runs.omitted) rows.push(h("div", { text: `${runs.omitted} more attempts omitted` }));
  return h("div", { class: "flake-runs desc", role: "list", "aria-label": "Counted retry attempts" }, ...rows);
}
