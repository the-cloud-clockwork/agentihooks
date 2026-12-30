function atOnce() {
  // ruleid: swarm-tables-asked-first
  async function seedOnce() {
    generation++;
    await Promise.allSettled([loadPart("meta")]);
  }
  // ruleid: swarm-tables-asked-first
  loadSwarm(SWARM_PARTS.slice(TABLE_PARTS)).catch(() => null);
}

function tablesFirst() {
  // ok: swarm-tables-asked-first
  async function seedOnce() {
    await afterTables();
    generation++;
    await Promise.allSettled([loadPart("meta")]);
  }
  // ok: swarm-tables-asked-first
  afterTables().then(() => loadSwarm(SWARM_PARTS.slice(TABLE_PARTS)));
}
