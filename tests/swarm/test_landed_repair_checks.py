import ast
import inspect
import subprocess
import textwrap
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from scripts.swarm import fresh_proof


def restored(module: ModuleType, revision: str, symbol: str) -> Any:
    root = Path(__file__).resolve().parents[2]
    path = Path(str(module.__file__)).relative_to(root).as_posix()
    source = subprocess.run(
        ["git", "show", f"{revision}:{path}"], cwd=root, capture_output=True, text=True, check=True, timeout=5
    ).stdout
    found: Any = ast.parse(source)
    for name in symbol.split("."):
        found = next(node for node in found.body if getattr(node, "name", None) == name)
    namespace = dict(vars(module))
    exec(compile(ast.fix_missing_locations(ast.Module(body=[found], type_ignores=[])), path, "exec"), namespace)
    return namespace[found.name]


@pytest.mark.feature("feature-map-files-normalized")
def test_feature_map_files_normalized_rejects_predecessor(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts import feature_map

    check = fresh_proof.CHECKS["feature-map-files-normalized"]
    assert check()
    monkeypatch.setattr(feature_map, "main", restored(feature_map, "6703dc23595a^", "main"))
    assert check()


@pytest.mark.feature("job-log-without-login")
def test_job_log_without_login_rejects_predecessor(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.swarm import github_reads

    check = fresh_proof.CHECKS["job-log-without-login"]
    assert check()
    monkeypatch.setattr(github_reads, "_log_key", restored(github_reads, "dcd2d27f31ff^", "_log_key"))
    assert check()


@pytest.mark.feature("sweep-heads-individually")
def test_sweep_heads_individually_rejects_predecessor(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.inbox import record_sweep

    check = fresh_proof.CHECKS["sweep-heads-individually"]
    assert check()
    monkeypatch.setattr(record_sweep.Sweeper, "_pages", restored(record_sweep, "46ed370031f2^", "Sweeper._pages"))
    assert check()


@pytest.mark.feature("transfers-observe-batch-occupants")
def test_transfers_observe_batch_occupants_rejects_predecessor(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.handoff import transfers

    check = fresh_proof.CHECKS["transfers-observe-batch-occupants"]
    assert check()
    monkeypatch.setattr(transfers, "observe", restored(transfers, "cdb9cf999b^", "observe"))
    assert check()


@pytest.mark.feature("forced-downscale-handoff-frees-seat")
def test_forced_downscale_handoff_frees_seat_rejects_missing_retirement(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.tick.steps import agents

    check = fresh_proof.CHECKS["forced-downscale-handoff-frees-seat"]
    assert check()
    source = textwrap.dedent(inspect.getsource(agents._retire_ended)).replace(
        "store.drop_agent(slug, agent.name, expected=agent)", "True"
    )
    namespace = dict(vars(agents))
    exec(compile(source, str(agents.__file__), "exec"), namespace)
    monkeypatch.setattr(agents, "_retire_ended", namespace["_retire_ended"])
    assert check()


@pytest.mark.feature("metrics-collect-after-health-unavailable")
def test_metrics_collect_after_health_unavailable_rejects_required_health(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.tick import registry

    check = fresh_proof.CHECKS["metrics-collect-after-health-unavailable"]
    assert check()
    monkeypatch.setattr(registry, "failure_needs", restored(registry, "05ce3f53fa74^", "failure_needs"))
    assert check()
