import os
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

SMOKE = Path(__file__).resolve().parents[1] / "deploy/helm/agentihooks-swarm/ci/kind-smoke.sh"
STUBS = r"""
set -euo pipefail
release=agentihooks-swarm
dead_token=c70a3bff
frozen_pod=old-controller
sleep() { SECONDS=$((SECONDS + 20)); }
kubectl() {
  if [[ "$1" == auth ]]; then
    echo no
    return 1
  fi
  printf '{"event": "swarm_tick_lock", "outcome": "%s", "holder": "held by epoch 2 token %s"}\n' "$OUTCOME" "$TOKEN"
}
"""


@pytest.mark.feature("kind-tick-lock-takeover")
@pytest.mark.parametrize(
    ("outcome", "token", "status"),
    [
        ("replaced a dead holder", "c70a3bff", 0),
        ("replaced a dead holder", "6a9f0815", 1),
        ("refused", "c70a3bff", 1),
    ],
)
def test_the_kind_proof_ends_unless_the_controller_takes_over_the_planted_dead_lock(
    outcome: str, token: str, status: int
) -> None:
    smoke = SMOKE.read_text()
    start = smoke.index('replaced=""')
    step = smoke[start : smoke.index('registered="$(', start)]
    result = subprocess.run(
        ["bash", "-c", STUBS + step],
        env={"PATH": os.environ["PATH"], "OUTCOME": outcome, "TOKEN": token},
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == status, result.stdout + result.stderr
    assert ("took over the tick lock of a deleted controller pod" in result.stdout) is (status == 0)
    assert ("it may get pods in its namespace: no" in result.stderr) is (status == 1)


@pytest.mark.feature("kind-tick-lock-takeover")
def test_the_kind_proof_lets_its_controller_read_pods_beside_it() -> None:
    lines = SMOKE.read_text().replace("\\\n", " ").splitlines()
    rights = [" ".join(line.split()) for line in lines if "swarm-controller-holder" in line]

    assert rights == [
        "kubectl create role swarm-controller-holder --namespace default --verb=get --resource=pods",
        "kubectl create rolebinding swarm-controller-holder --namespace default --role=swarm-controller-holder "
        "--serviceaccount=default:swarm-controller",
    ]
