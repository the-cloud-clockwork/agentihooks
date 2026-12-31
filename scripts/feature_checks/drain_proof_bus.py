"""Live check that the drain proof of the chart waits for an answer of its message server before it uses the store, and
that the smoke test shows the proof's own words when it fails."""

PROOF = "deploy/helm/agentihooks-swarm/ci/hive-drain-proof.sh"
SMOKE = "deploy/helm/agentihooks-swarm/ci/kind-smoke.sh"
FIRST_USE = "\nin_store "
WAITS = ("socket.create_connection((sys.argv[1], 4222)", 'b"INFO "', "message server of the drain proof never answered")
KEEPS = ('| tee "$ca_dir/drain-proof.log" &', 'tail -n 50 "$ca_dir/drain-proof.log" >&2')


def waited() -> bool:
    """Whether every part of the wait stands before the first use of the store and the smoke test keeps the log."""
    from scripts.feature_checks import shipped_file

    before, used, _ = shipped_file.text(PROOF).partition(FIRST_USE)
    smoke = shipped_file.text(SMOKE)
    return bool(used) and all(part in before for part in WAITS) and all(part in smoke for part in KEEPS)
