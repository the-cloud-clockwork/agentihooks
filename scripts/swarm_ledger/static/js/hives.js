import { $, h } from "./dom.js";
import { readHives, writeHive } from "./api.js";
import { showNote } from "./controls.js";
import { renderLogins } from "./logins.js";
import { unchanged } from "./render_cycle.js";
import { UNNAMED, label, pending, renderQuota, swarm, swarmControl } from "./swarm.js";

const HIVES_READ_MS = 15000, LATE_MS = 700;
let hives = null, hivesFailed = false, hivesRead = null, hivesAt = -Infinity;

function askHives() {
  return readHives().then((resp) => (resp.ok ? resp.json() : Promise.reject(resp.status)));
}

async function firstHives() {
  const first = askHives();
  const late = await Promise.race([first.then(() => false), new Promise((resolve) => setTimeout(resolve, LATE_MS, true))]);
  return late ? Promise.any([first, askHives()]) : first;
}

function loadHives() {
  if (hivesRead || Date.now() - hivesAt < HIVES_READ_MS) return;
  hivesAt = Date.now();
  hivesRead = firstHives()
    .then((reply) => { hives = reply.data; hivesFailed = false; renderHives(); renderQuota(swarm, Date.now()); })
    .catch(() => { hivesFailed = true; renderHives(); })
    .finally(() => { hivesRead = null; });
}

export function hivesAsked() {
  return hivesRead || Promise.resolve();
}

function called(hive) {
  return hive.name || UNNAMED;
}

function flag(hive, field) {
  const pick = h("select", { class: "hl-pick", "data-hive": hive.id, "data-hive-field": field, "aria-label": `${called(hive)} ${field}` },
    ...["yes", "no"].map((value) => h("option", { value, text: value })));
  pick.value = hive[field];
  return pick;
}

function text(hive, field, value, width) {
  const input = h("input", { class: width ? "sw-num" : "hl-note", type: "text", "data-hive": hive.id, "data-hive-field": field,
    "aria-label": `${called(hive)} ${field.replace("_", " ")}`, ...(width ? { inputmode: "numeric" } : {}) });
  input.value = value;
  return input;
}

function moveButton(hive) {
  const here = hive.master && swarm && hive.master.slug === swarm.config.slug;
  return h("button", { class: "sw-btn", type: "button", "data-move-master": hive.id, disabled: !swarm || !!pending || !hive.live || !!here,
    "aria-label": `Move master to ${called(hive)}`, text: "move master" });
}

function ceilingCell(hive) {
  const capped = hive.cap != null;
  const tip = capped ? (hive.unread || hive.cap !== hive.max_agents) && `capped at ${hive.cap}` : "computed from the hive's own memory, swap and load";
  return h("span", { title: tip },
    ceilingBox(hive), label(capped ? "cap" : "auto", capped ? "pending" : "auto"));
}

function ceilingBox(hive) {
  const box = text(hive, "max_agents", hive.unread ? "" : String(hive.max_agents), true);
  if (hive.unread) box.placeholder = "unknown";
  return box;
}

function nameCell(hive) {
  const pods = Object.keys(hive.members || {}).sort((a, b) => (a < b ? -1 : 1)), name = h("span", { class: "sw-id", title: called(hive), text: called(hive) });
  return !(hive.members_wanted > 1) ? name : h("span", {}, name, h("span", { class: "sw-sub", title: pods.join(" · "), text: pods.join(" · ") }));
}

function stateCell(hive) {
  const parts = hive.parts || [], state = label(hive.live ? "live" : "quiet", hive.live ? "live" : "stalled");
  if (!hive.live || !parts.length || parts.some((part) => part.live)) return state;
  const mark = label("masters lost", "stalled");
  mark.title = `${parts.map((part) => part.name).join(", ")} sends no heartbeat`;
  return h("span", {}, state, " ", mark);
}

function hiveRow(hive) {
  const values = [nameCell(hive), stateCell(hive),
    flag(hive, "ui"), flag(hive, "ephemeral"), text(hive, "excluded", (hive.excluded || []).join(",")),
    ceilingCell(hive), `${hive.agents}/${hive.unread ? "?" : hive.max_agents}`,
    hive.master ? h("span", { class: "sw-id", title: hive.master.name, text: hive.master.name }) : "—", moveButton(hive)];
  return h("tr", { id: `hive-${hive.id}` }, ...values.map((v) => (v.nodeType ? h("td", {}, v) : h("td", { text: v }))));
}

export function renderHives(force) {
  loadHives();
  if ($("swarm").hidden || (!force && $("swarm-hives").contains(document.activeElement))) return;
  const list = hives || [];
  if (unchanged($("swarm-hives"), [hives !== null, list, hivesFailed, pending, swarm && swarm.config.slug], force)) return;
  $("hives-count").textContent = hivesFailed ? "—" : `${list.filter((hive) => hive.live).length} live · ${list.length} ${list.length === 1 ? "hive" : "hives"}`;
  $("swarm-hives").replaceChildren(...(list.length ? list.map(hiveRow)
    : [h("tr", { class: "sw-empty" }, h("td", { colspan: "9", text: hivesFailed ? "Could not read hives." : hives ? "No hives registered." : "Reading hives…" }))]));
  renderLogins(list);
}

function value(input) {
  const raw = input.value.trim(), field = input.dataset.hiveField;
  if (field === "excluded") return raw.split(",").map((name) => name.trim()).filter(Boolean);
  if (field === "max_agents") return /^\d+$/.test(raw) ? Number(raw) : raw || "auto";
  return raw;
}

async function saveHive(input) {
  showNote("pending", "hive");
  try {
    const resp = await writeHive(input.dataset.hive, { [input.dataset.hiveField]: value(input) });
    const reply = await resp.json().catch(() => ({}));
    if (!resp.ok) throw new Error((reply.error && reply.error.message) || `server answered ${resp.status}`);
    hives = (hives || []).map((hive) => (hive.id === reply.data.id ? reply.data : hive));
    showNote("done", "hive");
  } catch (e) {
    showNote("error", "hive", e instanceof TypeError ? "ledger server unreachable" : e.message);
  }
  renderHives(true);
  renderQuota(swarm, Date.now(), true);
}

export function wireHives() {
  $("swarm-hives").addEventListener("change", (event) => {
    const input = event.target.closest("[data-hive-field]");
    if (input) saveHive(input);
  });
  $("swarm-hives").addEventListener("click", (event) => {
    const button = event.target.closest("button[data-move-master]");
    if (button) swarmControl({ action: "master_move", hive: button.dataset.moveMaster });
  });
}
