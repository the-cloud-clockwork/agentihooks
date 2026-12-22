import { SLUG } from "./config.js";
import { $, setText } from "./dom.js";
import { readLife, writeBin } from "./api.js";
import { showNote } from "./controls.js";
import { clearWarning, leavesSoon, lifeText, swarmRule } from "./life_text.js";
import { tips } from "./state.js";

const READ_MS = 60000;
let life = null;
let sending = false;

export function renderLife() {
  $("swarm-life").hidden = !life;
  if (!life) return;
  const now = Date.now();
  $("life-active").checked = !!life.active;
  $("life-active").disabled = sending || life.where === "trash";
  setText($("life-when"), lifeText(life, life.where, now));
  $("life-when").classList.toggle("soon", leavesSoon(life, now));
  setText($("life-rule"), swarmRule(life.where, tips));
}

async function loadLife() {
  try {
    const resp = await readLife();
    if (resp.ok) life = (await resp.json()).data || null;
  } catch (e) {}
  renderLife();
}

async function setActive(on) {
  const warning = on ? "" : clearWarning(life, life.where, Date.now(), tips);
  if (warning && !confirm(warning)) return renderLife();
  const focused = document.activeElement === $("life-active");
  sending = true;
  $("life-active").disabled = true;
  try {
    const resp = await writeBin(on ? "activate" : "deactivate", SLUG);
    if (!resp.ok) throw new Error(`server answered ${resp.status}`);
    life = { ...life, active: on, leaves_at: null };
    showNote("done", "active");
    await loadLife();
  } catch (e) {
    showNote("error", "active", e instanceof TypeError ? "ledger server unreachable" : e.message);
  }
  sending = false;
  renderLife();
  if (focused) $("life-active").focus();
}

export function wireLife() {
  $("life-active").addEventListener("change", (ev) => setActive(ev.target.checked));
  loadLife();
  setInterval(() => { if (!document.hidden && !sending) loadLife(); }, READ_MS);
}
