function atOnce() {
  loadSwarm(SWARM_PARTS.slice(0, TABLE_PARTS)).catch(() => null);
  // ruleid: swarm-tables-asked-first
  seed().catch(() => null);
}

function tablesFirst() {
  afterTables().then(() => {
    // ok: swarm-tables-asked-first
    seed().catch(() => null);
    loadSwarm(SWARM_PARTS.slice(TABLE_PARTS)).catch(() => null);
  });
}
