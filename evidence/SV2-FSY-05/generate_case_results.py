"""Write the storage layout case results and their input manifest, naming the commit that holds every input."""

import hashlib
import json
import subprocess
from pathlib import Path

from tests.contracts.storage_layout.cases import case_a, case_b, case_c

ROOT = Path(__file__).resolve().parents[2]
INPUTS = (
    "scripts/swarm_v2/kubernetes/storage.py",
    "scripts/swarm_v2/kubernetes/spec.py",
    "scripts/swarm_v2/artifacts/publication.py",
    "docs/swarm-v2/schemas/pod-policy.json",
    "tests/contracts/storage_layout/test_pod_storage.py",
    "tests/contracts/storage_layout/test_publication.py",
    "tests/contracts/storage_layout/cases.py",
    "tests/contracts/storage_layout/tree_state.py",
    "evidence/SV2-FSY-05/generate_case_results.py",
    "Swarm-v2.md",
)
EVIDENCE_CLASS = (
    "mocked: rendered Pod manifests checked without a cluster, and a local artifact directory replaced by a file to "
    "model lost shared storage; no NFS, no Pod and no live rollout proof"
)


def _git(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True)


def main() -> int:
    if _git("diff", "--quiet", "HEAD", "--", *INPUTS).returncode:
        print("commit the case inputs first: results must name the commit that holds them")
        return 1
    output = Path(__file__).parent
    stamp = {"tested_commit": _git("rev-parse", "HEAD").stdout.strip(), "evidence_class": EVIDENCE_CLASS}
    passed = {}
    for name, case in (("a", case_a), ("b", case_b), ("c", case_c)):
        result = {**stamp, **case()}
        passed[name] = result["passed"]
        (output / f"{name}-result.json").write_text(json.dumps(result, indent=2) + "\n")
    inputs = {path: hashlib.sha256((ROOT / path).read_bytes()).hexdigest() for path in INPUTS}
    (output / "manifest.json").write_text(json.dumps({**stamp, "inputs": inputs}, indent=2) + "\n")
    print(passed)
    return 0 if all(passed.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
