import pytest

from scripts.hive import boot_clock

pytestmark = pytest.mark.unit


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


def test_the_machine_name_comes_from_hostname_then_the_kernel_host_name(monkeypatch):
    monkeypatch.setattr(boot_clock.socket, "gethostname", lambda: "kernel-host")
    assert boot_clock.name({"HOSTNAME": "pod-a"}) == "pod-a"
    assert boot_clock.name({}) == "kernel-host"


def test_read_pairs_the_name_and_the_boot_second(tmp_path, monkeypatch):
    path = tmp_path / "stat"
    path.write_text("btime 42\n")
    assert boot_clock.read({"HOSTNAME": "pod-a"}, path) == ("pod-a", 42)


def test_read_is_none_while_the_boot_second_cannot_be_read(tmp_path):
    assert boot_clock.read({"HOSTNAME": "pod-a"}, tmp_path / "missing") is None
