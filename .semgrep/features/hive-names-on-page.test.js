function row(h, hive, a, field) {
  return [
    // ruleid: feature-hive-names-on-page
    h("select", { "data-hive": hive.id, "aria-label": `${hive.id} ${field}` }),
    // ruleid: feature-hive-names-on-page
    h("span", { class: "sw-id", title: hive.id }),
    // ruleid: feature-hive-names-on-page
    h("span", { text: hive.name || hive.id }),
    // ruleid: feature-hive-names-on-page
    h("span", { class: "sw-sub", title: `hive ${a.hive}` }),
    // ok: feature-hive-names-on-page
    h("select", { "data-hive": hive.id, "aria-label": `${hive.name} ${field}` }),
    // ok: feature-hive-names-on-page
    h("span", { class: "sw-sub", title: a.hive_name, text: a.hive_name }),
    // ok: feature-hive-names-on-page
    h("tr", { id: `hive-${hive.id}` }),
  ];
}

module.exports = row;
