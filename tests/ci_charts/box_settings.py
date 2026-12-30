"""Which boxes the chart touches, and with which values."""

import subprocess
from typing import Any

import pytest
import yaml

from tests.ci_box_settings.chart import CHART, EXAMPLE, files
from tests.ci_box_settings.chart import environment as given_environment


def helm(*settings: str) -> subprocess.CompletedProcess[str]:
    """Render the chart with its example values and the given --set values."""
    command = ["helm", "template", "ci-box-settings", str(CHART), "-f", str(EXAMPLE), "--namespace", "kube-system"]
    command += [part for setting in settings for part in ("--set", setting)]
    return subprocess.run(command, capture_output=True, text=True, check=False)


def render(*settings: str) -> dict[tuple[str, str], dict[str, Any]]:
    """Return the rendered objects by kind and name."""
    done = helm(*settings)
    assert done.returncode == 0, done.stderr
    return {(doc["kind"], doc["metadata"]["name"]): doc for doc in yaml.safe_load_all(done.stdout) if doc}


def boxes() -> dict[str, dict[str, Any]]:
    return yaml.safe_load(EXAMPLE.read_text())["nodes"]


def pod(daemonset: dict[str, Any]) -> dict[str, Any]:
    return daemonset["spec"]["template"]["spec"]


def environment(daemonset: dict[str, Any]) -> dict[str, str]:
    (container,) = pod(daemonset)["containers"]
    return {entry["name"]: entry["value"] for entry in container["env"]}


def test_the_example_renders_exactly_the_boxes_it_names() -> None:
    names = {f"ci-box-settings-{node}" for node in boxes()}
    assert set(render()) == {(kind, name) for kind in ("ConfigMap", "DaemonSet") for name in names}


def test_no_box_renders_nothing() -> None:
    assert render("nodes=null") == {}


def test_one_box_gets_one_daemonset_and_its_values() -> None:
    docs = render("nodes.ci-node-1.enabled=true")
    name = "ci-box-settings-ci-node-1"
    mine = {("ConfigMap", name), ("DaemonSet", name)}
    assert mine <= set(docs)
    assert set(docs) - mine == set(render()) - mine
    spec = pod(docs["DaemonSet", name])
    assert spec["nodeSelector"] == {
        "kubernetes.io/hostname": "ci-node-1",
        "example.com/node-pool": "ci",
    }
    assert "affinity" not in spec
    assert environment(docs["DaemonSet", name]) == {
        "NODE_NAME": "ci-node-1",
        "ENABLED": "true",
        "ROOT_MOUNT": "noauto_da_alloc,commit=60,noatime",
        "KEEP_FREE": "",
        "SAVE_ROOT_EVERY": "",
    }
    data = docs["ConfigMap", name]["data"]
    assert data["sysctls"].splitlines() == [
        "vm.dirty_background_ratio = 40",
        "vm.dirty_expire_centisecs = 360000",
        "vm.dirty_ratio = 60",
        "vm.dirty_writeback_centisecs = 90000",
        "vm.watermark_boost_factor = 0",
    ]
    assert data["sysctl-defaults"].splitlines() == [
        "vm.dirty_background_ratio = 10",
        "vm.dirty_expire_centisecs = 3000",
        "vm.dirty_ratio = 20",
        "vm.dirty_writeback_centisecs = 500",
        "vm.watermark_boost_factor = 15000",
    ]
    assert data["50-volatile.toml"].splitlines() == [
        "version = 3",
        "",
        "[plugins.'io.containerd.snapshotter.v1.overlayfs']",
        '  mount_options = ["volatile"]',
    ]


def test_the_script_tests_of_the_suite_run_on_what_the_chart_renders() -> None:
    docs = render("nodes.ci-node-1.enabled=true")
    name = "ci-box-settings-ci-node-1"
    assert docs["ConfigMap", name]["data"] == files()
    assert environment(docs["DaemonSet", name]) == given_environment("ci-node-1", "true")
    own = [f"nodes.ci-node-1.{setting}" for setting in ("podDisk=300G", "keepFree=12G", "saveRootEvery=30")]
    docs = render("nodes.ci-node-1.enabled=true", *own)
    assert docs["ConfigMap", name]["data"] == files("300G")
    assert environment(docs["DaemonSet", name]) == given_environment("ci-node-1", "true", "12G", "30")


def test_a_pod_disk_goes_to_the_box_that_names_one() -> None:
    docs = render("nodes.ci-node-1.enabled=true", "nodes.ci-node-1.podDisk=300G", "nodes.ci-node-2.podDisk=null")
    sizes = {name: doc["data"]["pod-disk"] for (kind, name), doc in docs.items() if kind == "ConfigMap"}
    assert sizes == {"ci-box-settings-ci-node-1": "300G\n", "ci-box-settings-ci-node-2": "\n"}
    done = helm("nodes.ci-node-1.podDisk=300G", "throwaway={/var/lib/cni/networks}")
    assert done.returncode != 0
    assert "podDisk needs /var/lib/kubelet/pods in throwaway" in done.stderr


def test_a_second_box_leaves_the_first_as_it_was() -> None:
    first = render("nodes.ci-node-1.enabled=true")
    both = render("nodes.ci-node-1.enabled=true", "nodes.ci-node-2.enabled=false")
    assert {key: both[key] for key in first} == first
    off = both["DaemonSet", "ci-box-settings-ci-node-2"]
    assert environment(off)["ENABLED"] == "false"


def test_a_value_can_be_tried_on_one_box_alone() -> None:
    both = ("nodes.ci-node-1.enabled=true", "nodes.ci-node-2.enabled=true")
    before = render(*both)
    after = render(
        *both,
        r"nodes.ci-node-1.sysctls.vm\.dirty_ratio=50",
        r"nodes.ci-node-1.rootMount=commit=30\,noatime",
    )
    tried = "ci-box-settings-ci-node-1"
    assert {key for key in after if after[key] != before[key]} == {
        ("ConfigMap", tried),
        ("DaemonSet", tried),
    }
    assert after["ConfigMap", tried]["data"]["sysctls"].splitlines() == [
        "vm.dirty_background_ratio = 40",
        "vm.dirty_expire_centisecs = 360000",
        "vm.dirty_ratio = 50",
        "vm.dirty_writeback_centisecs = 90000",
        "vm.watermark_boost_factor = 0",
    ]
    options = environment(after["DaemonSet", tried])["ROOT_MOUNT"]
    assert options == "commit=30,noatime"


def test_a_kernel_value_taken_out_goes_back_to_its_default() -> None:
    docs = render("nodes.ci-node-1.enabled=true", r"sysctls.vm\.dirty_ratio=null")
    data = docs["ConfigMap", "ci-box-settings-ci-node-1"]["data"]
    assert "vm.dirty_ratio = 20" in data["sysctls"].splitlines()


def test_no_file_waits_longer_than_two_hours() -> None:
    """A file waits at most the expiry plus one turn of the timer that looks for old files."""
    data = render("nodes.ci-node-1.enabled=true")["ConfigMap", "ci-box-settings-ci-node-1"]["data"]
    given = dict(line.split(" = ") for line in data["sysctls"].splitlines())
    waits = int(given["vm.dirty_expire_centisecs"]) + int(given["vm.dirty_writeback_centisecs"])
    assert waits / 100 <= 7200


@pytest.mark.parametrize(
    ("setting", "reason"),
    [
        ("rootMount=nobarrier", 'cannot set the mount option "nobarrier"'),
        ("rootMount=commit=0", 'cannot set the mount option "commit=0"'),
        (r"sysctls.vm\.swappiness=1", "has no entry in sysctlDefaults"),
        ("sysctl.a=1", "takes enabled, sysctls, rootMount, podDisk, keepFree and saveRootEvery only"),
        ("podDisk=300", "podDisk must be a size like 300G"),
        ("podDisk=true", "podDisk must be a size like 300G"),
        ("podDisk=0G", "podDisk must be a size like 300G"),
        ("keepFree=8", "keepFree must be 1G to 16G"),
        ("keepFree=0G", "keepFree must be 1G to 16G"),
        ("keepFree=17G", "keepFree must be 1G to 16G"),
        ("saveRootEvery=5", "saveRootEvery must be 10 to 99 seconds"),
        ("saveRootEvery=30s", "saveRootEvery must be 10 to 99 seconds"),
    ],
)
def test_a_value_the_box_could_not_take_back_fails_the_render(setting: str, reason: str) -> None:
    done = helm("nodes.ci-node-1.enabled=true", f"nodes.ci-node-1.{setting}")
    assert done.returncode != 0
    assert reason in done.stderr


@pytest.mark.parametrize("enabled", ["true", "false"])
@pytest.mark.parametrize("node", ["control-plane-1", "storage-1"])
def test_a_node_that_is_not_a_ci_box_fails_the_render(node: str, enabled: str) -> None:
    done = helm(f"nodes.{node}.enabled={enabled}")
    assert done.returncode != 0
    assert f"{node} is not a CI box" in done.stderr


def test_a_box_without_a_clear_yes_or_no_fails_the_render() -> None:
    done = helm("nodes.ci-node-1.enabled=yes")
    assert done.returncode != 0
    assert "nodes.ci-node-1 needs enabled: true or enabled: false" in done.stderr


@pytest.mark.parametrize(
    "folder",
    [
        "/var/lib/rancher/k3s/agent",
        "/var/lib/rancher/k3s/storage/pvc-1",
        "/var/lib/shared-data",
        "/etc/rancher/k3s",
        "/var/lib",
        "/var/lib/a/../rancher",
    ],
)
def test_a_kept_folder_cannot_be_listed_as_throwaway(folder: str) -> None:
    done = helm(f"extraThrowaway={{{folder}}}", "nodes.ci-node-1.enabled=true")
    assert done.returncode != 0
    assert folder in done.stderr
