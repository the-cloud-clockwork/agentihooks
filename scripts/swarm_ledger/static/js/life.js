import { SLUG } from "./config.js";
import { $, setText } from "./dom.js";
import { writeBin } from "./api.js";
import { showNote } from "./controls.js";
import { leavesSoon, lifeText, swarmRule } from "./life_text.js";
import { rereadMeta } from "./seed.js";
import { tips } from "./state.js";
import { meta } from "./sync.js";

let sent = null;

export function renderLife() {
  const life = meta.life, waits = !!sent && sent.life === life;
  $("swarm-life").hidden = !life;
  if (!life) return;
  const now = Date.now();
  $("life-active").checked = waits ? sent.on : !!life.active;
  $("life-active").disabled = life.place === "bin" || (waits && !sent.done);
  setText($("life-when"), waits ? "" : lifeText(life, life.place, now));
  $("life-when").classList.toggle("soon", !waits && leavesSoon(life, now));
  setText($("life-rule"), swarmRule(life.place, tips));
}

async function setActive(on) {
  const focused = document.activeElement === $("life-active");
  sent = { life: meta.life, on, done: false };
  renderLife();
  try {
    const resp = await writeBin(on ? "activate" : "deactivate", SLUG);
    if (!resp.ok) throw new Error(`server answered ${resp.status}`);
    sent.done = true;
    showNote("done", "active");
    rereadMeta();
  } catch (e) {
    sent = null;
    showNote("error", "active", e instanceof TypeError ? "ledger server unreachable" : e.message);
  }
  renderLife();
  if (focused) $("life-active").focus();
}

export function wireLife() {
  $("life-active").addEventListener("change", (ev) => setActive(ev.target.checked));
}
