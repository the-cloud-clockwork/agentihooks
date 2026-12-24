import { h } from "./dom.js";

const FLAKE = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 2v20M3.3 7l17.4 10M3.3 17l17.4-10"/><path d="M9 4l3 2 3-2M9 20l3-2 3 2"/></svg>';

export function snowflake(title) {
  const el = h("span", { class: "snowflake", role: "img", title, "aria-label": title });
  el.innerHTML = FLAKE;
  return el;
}

const indexes = new WeakMap();

export function byId(list, id) {
  let index = indexes.get(list);
  let at = index && index.get(id);
  if (at === undefined || list[at]?.id !== id) {
    index = new Map();
    for (const [i, item] of list.entries()) if (!index.has(item.id)) index.set(item.id, i);
    indexes.set(list, index);
    at = index.get(id);
  }
  return at === undefined ? undefined : list[at];
}

const markSets = new WeakMap();

function marked(list, key) {
  let set = markSets.get(list);
  if (!set || set.size !== list.length) markSets.set(list, (set = new Set(list)));
  return set.has(key);
}

export function held(d, key) {
  return marked(d.marks.held, key);
}
