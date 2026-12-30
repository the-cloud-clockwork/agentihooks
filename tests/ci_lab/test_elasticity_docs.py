"""The lab reference page states the worker scaling, placement, resources and image the deployment chart uses."""

import re
from pathlib import Path

import pytest

PAGE = Path(__file__).resolve().parents[2] / "docs" / "reference" / "ci-lab.md"
STATED = (
    ("Packing", "between `elasticity.floorWorkers` (1) and `elasticity.ceilingWorkers` (8), its `maxReplicaCount`"),
    ("Packing", "`workersPerNode × nodeMax` (3 × 4 = 12)"),
    ("Packing", "From the fourth failed read of that query in a row"),
    ("Configuration", "| `elasticity.ceilingWorkers` | `8` |"),
    ("Configuration", "| `elasticity.nodeMax` | `4` |"),
    ("Configuration", "| `elasticity.fallbackFailures` | `3` |"),
    ("Configuration", "Failed trigger reads in a row that start no fallback; the next one, the fourth,"),
    ("Guard tests", "`maxReplicaCount` equals `ceilingWorkers`"),
    ("Worker loss troubleshooting", "Wait until five minutes after the kill"),
    ("Verify a redelivery", "the ServiceMonitor's scrape, every 3 minutes with a 170 second timeout"),
    ("Lower the worker floor", "The fourth failed trigger read in a row"),
    ("Lower the worker floor", "From the fourth failed read on, a Prometheus outage"),
    ("Lab panels", "No panel or dashboard variable holds a node cap"),
    ("Lab panels", "`elasticity.ceilingWorkers`, 8, in the lab chart"),
    ("Placement", "| `priorityClassName` | `ci-runner-low` |"),
    ("Placement", "`matchLabelKeys: [pod-template-hash]`"),
    ("Packing", "| `<domain>/ci-memory-mi` | `512`, taken from the limit | `512` |"),
    ("Packing", "| Eight, the ceiling | 2 | 4 GiB | 40 | 128 GiB |"),
    ("Isolation", "`seccompProfile` of type `Localhost` with `ci-lab-worker.json`"),
    ("Stop and rollout", "None manages the home lab nodes the workers run on"),
    ("Placement", "`worker.nodeSelector`"),
    ("Packing", '| `cpu` | `250m` | `"5"` |'),
    ("Packing", "| `memory` | `512Mi` | `16Gi` |"),
    ("Packing", "`Burstable`"),
    ("Stop and rollout", "`maxSurge: 0` and `maxUnavailable: 100%`"),
    ("Configuration", "| `worker.pinnedImage` |"),
    ("Worker scheduling priority", "`ci-runner-low` ranks lab worker pods at -100"),
)
RETIRED = (
    ("Packing", "3 × 7 = 21"),
    ("Packing", "after `elasticity.fallbackFailures` (3) failed reads"),
    ("Guard tests", "`maxReplicaCount` equals `workersPerNode × nodeMax`"),
    ("Verify a redelivery", "30 second scrape"),
    ("Lower the worker floor", "After `elasticity.fallbackFailures` failed trigger reads"),
    ("Lab panels", "holds `4`, the CI pool maximum"),
    ("Placement", "actions.github.com/scale-set-name"),
    ("Packing", "| `memory` | `512Mi` | `4Gi` |"),
    ("Isolation", "`Unconfined`"),
    ("Placement", "ci-lab-worker-preempt"),
    ("Packing", "`Guaranteed`"),
    ("Configuration", "worker.image.tag"),
    ("Worker scheduling priority", "`ci-lab-worker-preempt` ranks"),
)


def section(page: str, title: str) -> str:
    """Return the first section of that title on one line, up to the next heading of level three or above."""
    body = page.partition(f"# {title}\n")[2]
    return " ".join(re.split(r"\n#{1,3} ", body, maxsplit=1)[0].split())


def faults(page: str) -> list[str]:
    """Return one line per value the page does not state and per retired value it still states."""
    return [
        *(f"{title} lacks: {text}" for title, text in STATED if text not in section(page, title)),
        *(f"{title} still states: {text}" for title, text in RETIRED if text in section(page, title)),
    ]


@pytest.mark.feature("lab-reference-elasticity-values")
def test_the_lab_reference_states_the_chart_elasticity_values() -> None:
    assert faults(PAGE.read_text()) == []


@pytest.mark.feature("lab-reference-elasticity-values")
@pytest.mark.parametrize(("title", "text"), STATED)
def test_a_page_that_loses_a_value_is_named(title: str, text: str) -> None:
    wrapped = r"\s+".join(map(re.escape, text.split()))
    planted, count = re.subn(wrapped, "gone", PAGE.read_text())
    assert count
    assert f"{title} lacks: {text}" in faults(planted)


@pytest.mark.feature("lab-reference-elasticity-values")
@pytest.mark.parametrize(("title", "text"), RETIRED)
def test_a_page_with_an_old_value_is_named(title: str, text: str) -> None:
    planted = PAGE.read_text().replace(f"# {title}\n", f"# {title}\n\n{text}\n", 1)
    assert faults(planted) == [f"{title} still states: {text}"]
