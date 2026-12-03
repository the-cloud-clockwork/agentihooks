import os
import subprocess
from pathlib import Path
from typing import Any, cast

import pytest
import yaml

_ROOT = Path(__file__).resolve().parents[1]


def _steps():
    return yaml.safe_load((_ROOT / ".github/workflows/test.yml").read_text())["jobs"]["mutation-shard"]["steps"]


def test_mutation_cache_save_uses_a_presence_output_without_hashing_files():
    steps = _steps()
    save = next(step for step in steps if step.get("name") == "Save the merged test stats")
    assert "hashFiles" not in save["if"]
    probe = next(step for step in steps if step.get("id") == "merged-stats")
    eligibility = (
        "strategy.job-index == 0 && needs.mutation-plan.outputs.stats_parts != '[0]'"
        " && needs.mutation-plan.outputs.forwarded != 'true'"
    )
    assert probe["if"] == eligibility
    assert save["if"] == f"{eligibility} && steps.merged-stats.outputs.found == 'true'"
    cap = next(step for step in steps if step.get("name") == "Cap the merged test stats")
    assert steps.index(cap) < steps.index(probe) < steps.index(save)
    assert probe["shell"] == "bash"
    assert probe["timeout-minutes"] == 1


@pytest.mark.parametrize("cache_state", ["missing", "empty", "nested", "large"])
def test_mutation_cache_presence_step_reports_files_without_reading_contents(tmp_path, cache_state):
    probe = next(step for step in _steps() if step.get("id") == "merged-stats")
    cache = tmp_path / ".mutation-stats-cache"
    if cache_state != "missing":
        (cache / "nested").mkdir(parents=True)
    if cache_state in ("nested", "large"):
        with (cache / "nested" / "stats.json").open("wb") as stream:
            stream.truncate(16 * 1024**3 if cache_state == "large" else 1)
    output = tmp_path / "output"
    output.touch()
    result = subprocess.run(
        ["bash", "--noprofile", "--norc", "-e", "-o", "pipefail", "-c", probe["run"]],
        cwd=tmp_path,
        env={**os.environ, "GITHUB_OUTPUT": str(output)},
        capture_output=True,
        text=True,
        timeout=5,
    )
    assert result.returncode == 0, result.stderr
    assert output.read_text() == ("found=true\n" if cache_state in ("nested", "large") else "")


@pytest.fixture(scope="module")
def plan_steps() -> list[dict[str, Any]]:
    document = yaml.safe_load((_ROOT / ".github/workflows/test.yml").read_text())
    return cast(list[dict[str, Any]], document["jobs"]["mutation-plan"]["steps"])


@pytest.mark.feature("mutation-stats-fresh-inline-save")
def test_inline_cache_save_requires_fresh_records(plan_steps: list[dict[str, Any]]) -> None:
    save = next(step for step in plan_steps if step.get("name") == "Save the merged test stats")
    probe = next(step for step in plan_steps if step.get("name") == "Keep only the test stats the parts wrote")
    eligibility = "steps.collect.outputs.collected == 'true' && steps.plan.outputs.stats_parts == '[0]'"
    assert probe.get("id") == "fresh-stats"
    assert probe.get("shell") == "bash"
    assert probe.get("timeout-minutes") == 1
    assert probe["if"] == "steps.collect.outputs.collected == 'true'"
    assert save["if"] == f"{eligibility} && steps.fresh-stats.outputs.found == 'true'"
    assert "hashFiles" not in save["if"]
    assert plan_steps.index(probe) < plan_steps.index(save)
    for name in ("Upload the mutation stats parts", "Upload the parts' test stats cache"):
        upload = next(step for step in plan_steps if step.get("name") == name)
        assert upload["if"] == "steps.collect.outputs.collected == 'true'"


@pytest.mark.feature("mutation-stats-fresh-inline-save")
@pytest.mark.parametrize("cache_state", ["missing", "empty", "restored", "fresh"])
def test_inline_cache_probe_keeps_only_written_records_and_reports_presence(
    tmp_path: Path, plan_steps: list[dict[str, Any]], cache_state: str
) -> None:
    probe = next(step for step in plan_steps if step.get("name") == "Keep only the test stats the parts wrote")
    stats = tmp_path / ".mutation-stats"
    stats.mkdir()
    marker = stats / "collected-0"
    marker.touch()
    os.utime(marker, (10, 10))
    cache = tmp_path / ".mutation-stats-cache"
    if cache_state != "missing":
        cache.mkdir()
    if cache_state in ("restored", "fresh"):
        record = cache / "record.json"
        record.write_text("{}")
        stamp = 20 if cache_state == "fresh" else 5
        os.utime(record, (stamp, stamp))
    output = tmp_path / "output"
    output.touch()
    result = subprocess.run(
        ["bash", "--noprofile", "--norc", "-e", "-o", "pipefail", "-c", probe["run"]],
        cwd=tmp_path,
        env={**os.environ, "GITHUB_OUTPUT": str(output)},
        capture_output=True,
        text=True,
        timeout=5,
    )
    assert result.returncode == 0, result.stderr
    copied = tmp_path / ".mutation-stats-fresh" / "record.json"
    assert copied.exists() == (cache_state == "fresh")
    if cache_state == "fresh":
        assert copied.read_text() == "{}"
    assert output.read_text() == ("found=true\n" if cache_state == "fresh" else "")
