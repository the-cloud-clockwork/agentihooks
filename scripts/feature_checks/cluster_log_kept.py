"""Live check that the installed package hides the keys in the log of a throwaway cluster, asked in a new process, and
that the hive image proof keeps the node of a failed start and saves both logs through it."""

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = "deploy/worker/kind-proof.sh"
DEV = f"https://raw.githubusercontent.com/the-cloud-clockwork/agentihooks/dev/{SCRIPT}"
SECONDS = 60
CAUSE = "the API server did not answer in time"
PLANTED = ("plantd.0123456789abcdef", "LS0tLS1CRUdJTiplanted")
SAVED = ('| timeout 100 python3 -m scripts.cluster_log > "$out/node.txt"', '< "$out/cluster.log" > "$out/cluster.txt"')
HELPER = "create-kind-cluster.sh"
ENDS = (
    HELPER,
    'wait -n "$cluster_pid" "$build_pid"',
    'kill -- ${cluster_pid:+"-$cluster_pid"} ${build_pid:+"-$build_pid"}',
)


def hides() -> bool:
    """Whether a new process prints the cause of a planted log and none of its keys."""
    log = "".join(f"the node named {key}\n" for key in PLANTED) + f"{CAUSE}\n"
    command = [sys.executable, "-m", "scripts.cluster_log"]
    done = subprocess.run(command, cwd=ROOT, input=log, capture_output=True, text=True, timeout=SECONDS)
    return done.returncode == 0 and CAUSE in done.stdout and not any(key in done.stdout for key in PLANTED)


def saves(script: str) -> bool:
    """Whether the proof keeps the node of a failed start and saves both logs before it deletes the cluster."""
    before, _, _ = script.partition("  kind delete cluster ")
    creates = [line for line in script.splitlines() if HELPER in line]
    retained = bool(creates) and all("--retain" in line.split() for line in creates)
    return retained and all(part in before for part in SAVED)


def proof(root: Path) -> str:
    """The proof script at the root, or from dev where a package ships no deploy folder."""
    from scripts.feature_checks import pages_from_home

    path = root / SCRIPT
    return path.read_text() if path.is_file() else pages_from_home.read(DEV)


def kept(root: Path = ROOT) -> bool:
    """Whether the keys are hidden and the proof saves both logs."""
    return hides() and saves(proof(root))


def ends_at_once(root: Path = ROOT) -> bool:
    """Whether the proof starts its cluster through the helper that tries twice, waits for the first of the start and
    the build to end, and stops both in its cleanup."""
    script = proof(root)
    return all(part in script for part in ENDS)
