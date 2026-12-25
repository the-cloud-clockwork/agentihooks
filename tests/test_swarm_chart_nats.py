import hashlib
import re
import tarfile
from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]
CHART = ROOT / "deploy" / "helm" / "agentihooks-swarm"


def test_the_chart_pins_the_official_nats_chart_behind_its_enabled_switch():
    dependencies = yaml.safe_load((CHART / "Chart.yaml").read_text()).get("dependencies") or []
    nats = [dependency for dependency in dependencies if dependency.get("name") == "nats"]

    assert len(nats) == 1
    assert nats[0]["repository"] == "https://nats-io.github.io/k8s/helm/charts/"
    assert nats[0]["condition"] == "nats.enabled"
    assert re.fullmatch(r"\d+\.\d+\.\d+", str(nats[0]["version"]))


def test_the_pinned_nats_archive_is_committed_and_matches_its_recorded_digest():
    dependencies = yaml.safe_load((CHART / "Chart.yaml").read_text())["dependencies"]
    version = next(d["version"] for d in dependencies if d["name"] == "nats")
    archive = CHART / "charts" / f"nats-{version}.tgz"
    digest, path = (ROOT / "deploy/helm/agentihooks-swarm-deps.sha256").read_text().split()

    assert path == str(archive.relative_to(ROOT))
    assert hashlib.sha256(archive.read_bytes()).hexdigest() == digest
    with tarfile.open(archive) as bundle:
        assert yaml.safe_load(bundle.extractfile("nats/Chart.yaml"))["version"] == version
    assert sorted(p.name for p in (CHART / "charts").iterdir()) == [archive.name]


def test_the_bundled_nats_runs_by_default_with_jetstream_and_the_hub_address_left_to_it():
    values = yaml.safe_load((CHART / "values.yaml").read_text())

    assert values["nats"]["enabled"] is True
    assert values["nats"]["config"]["jetstream"]["enabled"] is True
    assert values["hub"]["bus"] == {"backend": "nats", "url": "", "scoped": True}


def test_the_kind_proof_verifies_the_dependency_before_any_render_and_checks_the_nats_switch():
    script = (CHART / "ci" / "kind-smoke.sh").read_text()
    build = script.index("sha256sum -c deploy/helm/agentihooks-swarm-deps.sha256")

    assert build < script.index("python3 tests/chart_")
    assert build < script.index("helm lint")
    assert build < script.index("helm template")
    assert 'python3 tests/chart_nats.py "$chart"' in script


def test_the_kind_install_runs_the_bundled_nats_from_the_mirror_and_names_no_redis():
    values = yaml.safe_load((CHART / "ci" / "kind-values.yaml").read_text())

    assert "enabled" not in values["nats"]
    assert values["nats"]["container"]["image"] == {"registry": "mirror.gcr.io/library"}
    assert "redis" not in values
