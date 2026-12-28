from pathlib import Path

import pytest

from scripts.hive import boot_clock

pytestmark = pytest.mark.unit

CHART = Path(__file__).resolve().parents[2] / "deploy" / "helm" / "agentihooks-swarm"


def test_the_boot_second_is_read_from_the_btime_line_of_proc_stat(tmp_path):
    path = tmp_path / "stat"
    path.write_text("cpu  0 0 0 0\nbtime 1700000000\nprocesses 1\n")
    assert boot_clock.booted_s(path) == 1700000000


def test_a_stat_file_with_no_btime_line_reads_no_boot_second(tmp_path):
    path = tmp_path / "stat"
    path.write_text("cpu  0 0 0 0\n")
    assert boot_clock.booted_s(path) is None


def test_a_stat_file_that_cannot_be_read_reads_no_boot_second(tmp_path):
    assert boot_clock.booted_s(tmp_path / "missing") is None


def test_the_machine_name_is_the_node_the_chart_names_to_a_pod_and_else_the_kernel_host_name(monkeypatch):
    monkeypatch.setattr(boot_clock.socket, "gethostname", lambda: "kernel-host")
    assert boot_clock.name({"AGENTIHOOKS_MACHINE": "worker-001", "HOSTNAME": "pod-a"}) == "worker-001"
    assert boot_clock.name({"HOSTNAME": "pod-a"}) == "kernel-host"


def test_the_chart_names_its_node_to_the_hub_and_to_every_hive_pod():
    named = (
        "- name: AGENTIHOOKS_MACHINE\n"
        "              valueFrom:\n"
        "                fieldRef:\n"
        "                  fieldPath: spec.nodeName\n"
    )
    for template in ("hub.yaml", "worker-hive.yaml"):
        assert named in (CHART / "templates" / template).read_text(), template


def test_the_boot_id_is_the_name_the_kernel_gave_this_boot_and_empty_while_it_cannot_be_read(tmp_path):
    path = tmp_path / "boot_id"
    path.write_text("6f1c3b1e-8a53-4c3e-9d2a-0c1f5d6e7a8b\n")
    assert boot_clock.boot_id(path) == "6f1c3b1e-8a53-4c3e-9d2a-0c1f5d6e7a8b"
    assert boot_clock.boot_id(tmp_path / "missing") == ""


def test_read_pairs_the_name_and_the_boot_second(tmp_path, monkeypatch):
    path = tmp_path / "stat"
    path.write_text("btime 42\n")
    assert boot_clock.read({"AGENTIHOOKS_MACHINE": "node-a"}, path) == ("node-a", 42)


def test_read_is_none_while_the_boot_second_cannot_be_read(tmp_path):
    assert boot_clock.read({"HOSTNAME": "pod-a"}, tmp_path / "missing") is None
