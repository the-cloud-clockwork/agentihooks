"""Live check that the installed launcher starts a proof swarm's session on the ledger folder the proof names while the
env files name the live ledger, that a proof set to the live ledger and a normal swarm still take the env files, and
that a proof naming no folder is refused. It opens no ledger: it reads the settings a session ends with, on a throwaway
home with made up addresses."""

import tempfile
from pathlib import Path

from scripts import proof_own_ledger
from scripts.feature_checks import proof_own_store

LIVE = "https://live.invalid:8765"
ADDRESSES = ("AGENTIHOOKS_HOSTED_LEDGER_URL", "AGENTIHOOKS_SWARM_DATABASE_URL", "LEDGER_URL", "SWARM_URL")
STORE = {"AGENTIHOOKS_BUS": "nats", proof_own_store.URL: proof_own_store.OWN}


def _refused(machine: dict[str, str]) -> bool:
    try:
        proof_own_store.session(machine, proof_own_store.PROOF, STORE)
    except ValueError as reason:
        return proof_own_ledger.FOLDER in str(reason) and LIVE not in str(reason)
    return False


def holds() -> bool:
    """Whether the proof keeps its own ledger, the served proof and the normal swarm the env files' one and the proof
    that names none is refused."""
    with tempfile.TemporaryDirectory(prefix="proof-own-ledger-") as folder:
        machine = proof_own_store.machine(Path(folder), "".join(f"{name}={LIVE}\n" for name in ADDRESSES))
        named = {**STORE, proof_own_ledger.FOLDER: f"{folder}/own-ledger"}
        proof = proof_own_store.session(machine, proof_own_store.PROOF, named)
        served = proof_own_store.session(
            machine, proof_own_store.PROOF, {**STORE, proof_own_ledger.SETTING: proof_own_ledger.SERVED}
        )
        normal = proof_own_store.session(machine, proof_own_store.NORMAL, STORE)
        own = proof.get(proof_own_ledger.FOLDER) == named[proof_own_ledger.FOLDER] and not set(ADDRESSES) & set(proof)
        live = all(seen.get(name) == LIVE for seen in (served, normal) for name in ADDRESSES)
        return own and live and _refused(machine)
