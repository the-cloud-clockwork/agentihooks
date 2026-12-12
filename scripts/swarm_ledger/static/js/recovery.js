import { $, clock, h } from "./dom.js";
import { firstPage, limit } from "./pages.js";
import { readFailed } from "./read_state.js";
import { cells, emptyRow, idCell, label, moreRow, pending, seatText, withId } from "./swarm.js";

function decided(card) {
  if (card && card.accepted) return h("span", { class: "sw-acts" }, label(card.accepted.text, "confirmed"), card.accepted.replacement ? idCell(card.accepted.replacement) : null);
  return card && card.requested ? label(card.requested_text, "pending") : null;
}

let handoffsSignature = null;

export function renderHandoffs(rows, sw) {
  const shown = firstPage("seats", rows, (r) => `seat-${r.seat}`);
  const signature = JSON.stringify([rows, (sw && sw.recovery && sw.recovery.cards) || [], pending, limit("seats"), readFailed("swarm/recovery"), readFailed("swarm/handoffs")]);
  if (handoffsSignature === signature) return;
  handoffsSignature = signature;
  const cards = new Map(((sw && sw.recovery && sw.recovery.cards) || []).map((card) => [card.seat, card]));
  $("handoff-count").textContent = `${rows.length} ${rows.length === 1 ? "seat" : "seats"}`;
  $("swarm-handoffs").replaceChildren(...(rows.length ? shown.map((r) => withId(cells(idCell(seatText(r.seat)), clock(r.at), r.reason,
    r.continuity ? label(r.continuity) : "—", r.binding ? h("span", {}, label(r.binding), r.bound_at && ` ${clock(r.bound_at)}`) : "—",
    r.awaiting ? decided(cards.get(r.seat)) || h("span", { class: "sw-ctl" }, ...(r.resume_available === false ? ["fresh"] : ["resume", "fresh"]).map((choice) => h("button", { class: "sw-btn", type: "button",
      "data-agent": r.awaiting, "data-restore-choice": choice, disabled: !!pending, text: choice === "resume" ? r.resume_label || choice : choice }))) : r.successor ? idCell(r.successor) : "—"), `seat-${r.seat}`))
    : [emptyRow(6, "No seats yet. Seats appear when agents start.")]), moreRow("seats", rows.length, "more seats", 6, () => renderHandoffs(rows, sw)) || "");
}
