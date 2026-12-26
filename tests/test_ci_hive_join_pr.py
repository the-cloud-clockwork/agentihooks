from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]


def workflow(name: str) -> dict:
    return yaml.safe_load((ROOT / f".github/workflows/{name}.yml").read_text())


def test_hive_join_mode_preserves_promotion_scenarios() -> None:
    steps = workflow("swarm-smoke")["jobs"]["smoke"]["steps"]
    full = next(step for step in steps if "scenarios in parallel" in step.get("name", ""))
    assert "scripts/packaging/hive-join-smoke.sh" in full["run"]
    caller = workflow("test")["jobs"]["swarm-image"]
    assert caller["uses"] == "./.github/workflows/swarm-smoke.yml"
    assert "github.event_name == 'workflow_dispatch'" in caller["if"]
