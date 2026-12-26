import re
import subprocess
import tarfile
from collections import defaultdict
from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]
ACTION = ".github/actions/nats-server/action.yml"
RELEASE = re.compile(r"^ *NATS_SERVER_RELEASE: v(\d+\.\d+\.\d+)$", re.MULTILINE)
NAMED = r"nats(-server)?[-:/_@ ]v?[0-9]+\.[0-9]+\.[0-9]+"
RECORDS = (":!evidence", ":!changelog.d", ":!CHANGELOG.md", ":!.test_durations*")


def _pinned() -> str:
    found = RELEASE.findall((ROOT / ACTION).read_text(encoding="utf-8"))
    assert len(found) == 1
    return found[0]


@pytest.mark.feature("message-server-one-version")
def test_every_tracked_file_names_the_message_server_version_of_the_server_action() -> None:
    command = ["git", "grep", "-zIioE", NAMED, "--", ".", *RECORDS]
    listed = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, check=True).stdout
    named: defaultdict[str, set[str]] = defaultdict(set)
    for line in listed.splitlines():
        name, found = line.split("\0", 1)
        named[name].add(re.split(r"[-:/_@ ]v?(?=\d)", found)[-1])
    pinned = _pinned()
    assert {name: found for name, found in named.items() if found != {pinned}} == {}
    assert {"compose.yaml", ".github/input-keys.json", "scripts/packaging/pull-runtime-image.sh"} <= set(named)


@pytest.mark.feature("message-server-one-version")
def test_the_bundled_chart_runs_the_message_server_version_of_the_server_action() -> None:
    archives = sorted((ROOT / "deploy/helm/agentihooks-swarm/charts").glob("nats-*.tgz"))
    with tarfile.open(archives[0]) as bundle:
        chart = bundle.extractfile("nats/Chart.yaml")
        assert chart is not None
        assert yaml.safe_load(chart)["appVersion"] == _pinned()


@pytest.mark.feature("message-server-one-version")
def test_the_saved_smoke_images_are_keyed_by_the_message_server_version() -> None:
    workflow = yaml.safe_load((ROOT / ".github/workflows/swarm-smoke.yml").read_text(encoding="utf-8"))
    keys = [
        step["with"]["key"]
        for step in workflow["jobs"]["smoke"]["steps"]
        if str(step.get("with", {}).get("path", "")).endswith("/swarm-smoke-runtime-images")
    ]
    assert keys == [f"swarm-smoke-runtime-images-nats-{_pinned()}"] * 2
