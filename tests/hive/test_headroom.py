import json
import math
import shutil
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest

from scripts.feature_checks.hive_reading_survives_dead_drive import windows_reads
from scripts.hive import cli, daemon, headroom, registry

if TYPE_CHECKING:
    from scripts.inbox.record_client import StoreClient

pytestmark = pytest.mark.unit

DEFAULT_CGROUP = headroom.CGROUP

MEMINFO = (
    "MemTotal:       16000000 kB\nMemAvailable:    8192000 kB\nSwapTotal:       2048000 kB\nSwapFree:  1024000 kB\n"
)


@pytest.fixture
def redis():
    from tests.store_double import StoreDouble

    return StoreDouble()


@pytest.fixture
def proc(tmp_path):
    folder = tmp_path / "proc"
    folder.mkdir()
    (folder / "loadavg").write_text("9.10 3.456 1.20 2/300 4000\n")
    (folder / "meminfo").write_text(MEMINFO)
    return folder


@pytest.fixture(autouse=True)
def agents(monkeypatch):
    found = {"claude": {}, "codex": {}}
    monkeypatch.setattr(headroom.account_sessions, "local_processes", lambda: found)
    return found


@pytest.fixture(autouse=True)
def disk(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    probed: list[Path] = []
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", lambda: home)
    monkeypatch.delenv("WORKTREE_ROOT", raising=False)
    monkeypatch.delenv("WT_MIN_FREE_GB", raising=False)

    def usage(path: Path) -> SimpleNamespace:
        probed.append(Path(path))
        return SimpleNamespace(total=100 * 2**30, used=90 * 2**30, free=int(9.9 * 2**30))

    monkeypatch.setattr(shutil, "disk_usage", usage)
    return probed


@pytest.fixture(autouse=True)
def cgroup(tmp_path, monkeypatch):
    folder = tmp_path / "cgroup"
    folder.mkdir()
    monkeypatch.setattr(headroom, "CGROUP", folder)
    return folder


def test_measure_reads_the_five_minute_load_and_available_memory(proc, monkeypatch):
    monkeypatch.setattr(headroom.os, "cpu_count", lambda: 8)
    assert headroom.measure(77_000, proc) == {
        "cpus": 8,
        "load1": 9.1,
        "load5": 3.456,
        "available_mb": 8000,
        "total_mb": 15625,
        "swap_used_mb": 1000,
        "swap_total_mb": 2000,
        "disk_free_gb": 9,
        "disk_floor_gb": 50,
        "agents": {"claude": 0, "codex": 0},
        "sessions": {"claude": [], "codex": []},
        "pending": 0,
        "measured_at": 77_000,
    }


def test_measure_reads_free_disk_at_the_nearest_existing_folder_of_the_worktree_root(proc, disk, tmp_path):
    assert headroom.measure(1, proc)["disk_free_gb"] == 9
    assert disk == [tmp_path / "home"]
    (tmp_path / "home" / "dev" / "worktrees").mkdir(parents=True)
    headroom.measure(1, proc)
    assert disk[-1] == tmp_path / "home" / "dev" / "worktrees"


def test_measure_follows_the_worktree_root_and_floor_the_hive_sets(proc, disk, tmp_path, monkeypatch):
    monkeypatch.setenv("WORKTREE_ROOT", str(tmp_path))
    monkeypatch.setenv("WT_MIN_FREE_GB", "80")
    measured = headroom.measure(1, proc)
    assert (measured["disk_free_gb"], measured["disk_floor_gb"], disk) == (9, 80, [tmp_path])


def test_measure_reads_only_the_worktree_disk(proc: Path, disk: list[Path], tmp_path: Path) -> None:
    with windows_reads() as attempted:
        reading = headroom.measure(1, proc)
    assert attempted == []
    assert reading is not None
    assert reading["disk_free_gb"] == 9
    assert "unreadable_disks" not in reading
    assert disk == [tmp_path / "home"]


@pytest.mark.feature("hive-reading-survives-dead-drive")
def test_no_windows_access_keeps_published_agents_and_linux_limits(
    proc: Path, agents: dict, redis: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.hive import admission

    monkeypatch.setattr(shutil, "disk_usage", lambda _path: SimpleNamespace(free=100 * 2**30))
    monkeypatch.setattr(headroom.os, "cpu_count", lambda: 32)
    for pid in range(100, 114):
        agents["claude"][pid] = {}
        session(proc, pid)
    with windows_reads() as attempted:
        headroom.publish(redis, "box", 5_000, proc)
    assert attempted == []
    reading = headroom.read(redis, "box", 5_000)
    assert reading is not None
    assert "unreadable_disks" not in reading
    assert reading["disk_free_gb"] == 100
    assert reading["agents"] == {"claude": 14, "codex": 0}
    assert len(reading["sessions"]["claude"]) == 14
    assert admission.front_door_room(reading).room > 0
    assert admission.front_door_room({**reading, "load5": 1000}).room == 0
    assert admission.front_door_room({**reading, "available_mb": 0}).room == 0
    assert admission.front_door_room({**reading, "disk_free_gb": 49}).reason == admission.DISK


@pytest.mark.feature("hive-reading-survives-dead-drive")
def test_unreadable_required_disk_keeps_admission_closed(proc: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.hive import admission

    def usage(path: Path) -> SimpleNamespace:
        raise OSError(5, "Input/output error", str(path))

    monkeypatch.setattr(shutil, "disk_usage", usage)
    assert headroom.measure(5_000, proc) is None
    assert admission.front_door_room(headroom.measure(5_000, proc)).room == 0


def test_measure_reads_an_empty_worktree_root_or_floor_as_unset_like_wt_sh(proc, disk, tmp_path, monkeypatch):
    monkeypatch.setenv("WORKTREE_ROOT", "")
    monkeypatch.setenv("WT_MIN_FREE_GB", "")
    measured = headroom.measure(1, proc)
    assert (measured["disk_floor_gb"], disk) == (50, [tmp_path / "home"])


def test_measure_counts_the_agent_processes_in_the_process_table_it_reads(proc, agents):
    agents.update({"claude": {11: "a", 12: "b"}, "codex": {13: "c"}})
    assert headroom.measure(1, proc)["agents"] == {"claude": 2, "codex": 1}


def session(proc: Path, pid: int, name: str = "", program: str = "claude") -> None:
    folder = proc / str(pid)
    folder.mkdir()
    (folder / "comm").write_text(f"{program}\n")
    (folder / "cmdline").write_bytes(f"{program}\0".encode())
    (folder / "environ").write_bytes(f"HOME=/h\0AGENTIHOOKS_AGENT_NAME={name}\0".encode() if name else b"HOME=/h\0")


@pytest.mark.feature("one-agent-count-per-hive")
def test_measure_names_every_open_session_and_leaves_the_count_behind_the_limit_as_it_is(
    proc: Path, agents: dict[str, dict[int, str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    session(proc, 11, "engineer@1")
    session(proc, 12)
    session(proc, 13, "ci@1", "codex")
    session(proc, 14, "master@1")
    session(proc, 15, "ended", "bash")
    agents.update({"claude": {11: "a", 12: "a"}, "codex": {13: "c"}})
    monkeypatch.setattr(headroom.account_sessions, "handed_off_pids", lambda: {11, 14, 15, 16})

    measured = headroom.measure(1, proc)

    assert measured is not None
    assert measured["sessions"] == {"claude": ["", "engineer@1", "master@1"], "codex": ["ci@1"]}
    assert measured["agents"] == {"claude": 2, "codex": 1}


@pytest.mark.feature("hive-answers-unnamed-session")
def test_measure_lists_only_the_id_and_name_of_open_sessions_without_an_agent_name(
    proc: Path, agents: dict[str, dict[int, str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    from hooks.context import broadcast

    for pid in (11, 12, 14):
        session(proc, pid)
    session(proc, 13, "engineer@1")
    agents.update({"claude": {11: "a", 13: "a", 14: "a"}, "codex": {12: "c"}})
    rows = {
        "id-named-later": {"pid": 11, "name": "context-session", "cwd": "/private"},
        "id-plain": {"pid": 12},
        "id-agent": {"pid": 13, "name": "engineer@1"},
        "id-foreign": {"pid": 14, "process_namespace": "another"},
        "id-closed": {"pid": 15},
    }
    monkeypatch.setattr(broadcast, "get_active_sessions", lambda: rows)

    measured = headroom.measure(1, proc)

    assert measured is not None
    assert measured["addresses"] == ["context-session", "id-named-later", "id-plain"]
    assert measured["sessions"] == {"claude": ["", "", "engineer@1"], "codex": [""]}


def test_measure_rounds_the_memory_total_down_to_whole_megabytes(proc):
    (proc / "meminfo").write_text(MEMINFO.replace("16000000 kB", "16000900 kB"))
    total = headroom.measure(0, proc)["total_mb"]
    assert (type(total), total) == (int, 15625)


def test_measure_counts_one_cpu_when_the_count_is_unknown(proc, monkeypatch):
    monkeypatch.setattr(headroom.os, "cpu_count", lambda: None)
    assert headroom.measure(1, proc)["cpus"] == 1


def test_measure_is_none_without_a_memory_total(proc):
    (proc / "meminfo").write_text(MEMINFO.replace("MemTotal", "MemFree"))
    assert headroom.measure(1, proc) is None


@pytest.mark.parametrize("missing", ["loadavg", "meminfo"])
def test_measure_is_none_when_a_process_file_cannot_be_read(proc, missing):
    (proc / missing).unlink()
    assert headroom.measure(1, proc) is None


@pytest.mark.parametrize(("loadavg", "meminfo"), [("1.0\n", MEMINFO), ("1.0 x 1.0\n", MEMINFO), ("1 2 3\n", "")])
def test_measure_is_none_on_unreadable_numbers(proc, loadavg, meminfo):
    (proc / "loadavg").write_text(loadavg)
    (proc / "meminfo").write_text(meminfo)
    assert headroom.measure(1, proc) is None


def test_publish_expires_with_the_heartbeat(redis, proc, monkeypatch):
    monkeypatch.setattr(headroom.os, "cpu_count", lambda: 4)
    headroom.publish(redis, "box", 5_000, proc)
    assert json.loads(redis.get(f"{registry.key('box')}:headroom")) == {
        "cpus": 4,
        "load1": 9.1,
        "load5": 3.456,
        "available_mb": 8000,
        "total_mb": 15625,
        "swap_used_mb": 1000,
        "swap_total_mb": 2000,
        "disk_free_gb": 9,
        "disk_floor_gb": 50,
        "agents": {"claude": 0, "codex": 0},
        "sessions": {"claude": [], "codex": []},
        "pending": 0,
        "measured_at": 5_000,
    }
    assert 29_000 < redis.pttl(headroom.key("box")) <= 30_000


def test_measure_and_publish_read_the_host_process_files_by_default(redis):
    assert headroom.measure(1)["measured_at"] == 1
    headroom.publish(redis, "box", 2)
    assert json.loads(redis.get(headroom.key("box")))["measured_at"] == 2


def test_publish_writes_nothing_without_a_measurement(redis, proc):
    (proc / "loadavg").unlink()
    headroom.publish(redis, "box", 5_000, proc)
    assert redis.get(headroom.key("box")) is None


def test_read_takes_numbers_up_to_two_heartbeats_old(redis):
    assert headroom.STALE_MS == 2 * daemon.BEAT_SECONDS * 1000 == 30_000
    record = {"cpus": 2, "load5": 0.5, "available_mb": 100, "measured_at": 10_000}
    redis.set(headroom.key("box"), json.dumps(record))
    assert headroom.read(redis, "box", 40_000) == record
    assert headroom.read(redis, "box", 40_001) is None
    assert headroom.read(redis, "missing", 10_000) is None


def test_summary_names_each_number_or_missing_telemetry():
    record = {"cpus": 8, "load5": 3.456, "available_mb": 8000, "measured_at": 1}
    assert headroom.summary(record) == "cpus=8\tload5=3.46\tavailable-mb=8000"
    assert headroom.summary(None) == "headroom=missing"


@pytest.mark.parametrize(
    ("node", "pod", "shown"),
    [(10356, 2576, 2576), (1900, 2576, 1900)],
)
def test_summary_shows_the_tighter_of_node_and_pod_memory_with_the_pod_limit(node, pod, shown):
    record = {
        "cpus": 16,
        "load5": 4.73,
        "available_mb": node,
        "total_mb": 29857,
        "pod_total_mb": 4200,
        "pod_available_mb": pod,
        "measured_at": 1,
    }
    assert headroom.summary(record) == f"cpus=16\tload5=4.73\tavailable-mb={shown}\tpod-limit-mb=4200"


def test_summary_shows_node_memory_when_the_pod_reading_is_incomplete():
    record = {"cpus": 8, "load5": 1.0, "available_mb": 8000, "pod_total_mb": 4200, "measured_at": 1}
    assert headroom.summary(record) == "cpus=8\tload5=1.00\tavailable-mb=8000"


def test_beat_publishes_headroom_at_the_beat_time_in_whole_milliseconds(redis, monkeypatch):
    calls = []
    monkeypatch.setattr(
        daemon, "observe", lambda **kwargs: {"slots": [], "interactive": {}, "repos": [], "sessions": {}, "quota": {}}
    )
    monkeypatch.setattr(daemon.time, "time", lambda: 12.3456)
    monkeypatch.setattr(headroom, "publish", lambda client, hive, now_ms: calls.append((client, hive, now_ms)))
    daemon.beat(redis, "machine")
    assert calls == [(redis, "machine", 12_345)]


def test_beat_leaves_headroom_with_its_heartbeat_when_a_later_step_fails(redis, monkeypatch):
    monkeypatch.setattr(
        daemon, "observe", lambda **kwargs: {"slots": [], "interactive": {}, "repos": [], "sessions": {}, "quota": {}}
    )
    monkeypatch.setattr(daemon.time, "time", lambda: 12.3456)
    monkeypatch.setattr(headroom, "measure", lambda now_ms, proc, previous: {"measured_at": now_ms})

    def fails(*args):
        raise RuntimeError("herdr timed out")

    monkeypatch.setattr(daemon, "execution_report", fails)
    with pytest.raises(RuntimeError, match="^herdr timed out$"):
        daemon.beat(redis, "machine")
    assert registry.show(redis, "machine")["heartbeat_at"] == 12345
    assert json.loads(redis.get(headroom.key("machine")))["measured_at"] == 12_345


def test_hive_list_shows_live_headroom_beside_each_hive(redis, monkeypatch, capsys):
    monkeypatch.setattr(cli, "redis_client", lambda: redis)
    monkeypatch.setattr(cli, "now_ms", lambda: 40_000)
    registry.update(redis, "box", ["ui=no"])
    registry.update(redis, "old", ["ui=no"])
    record = {"cpus": 8, "load5": 1.0, "available_mb": 512, "measured_at": 20_000}
    redis.set(headroom.key("box"), json.dumps(record))
    redis.set(headroom.key("old"), json.dumps({**record, "measured_at": 9_999}))
    assert cli.main(["list"]) == 0
    assert capsys.readouterr().out == (
        "box\tstale\tui=no\tworkers=0 of 0 (auto)\tagents=0\texcluded=master\tcpus=8\tload5=1.00\tavailable-mb=512\trelease=unknown\n"
        "old\tstale\tui=no\tworkers=0 of unknown (auto)\tagents=0\texcluded=master\theadroom=missing\trelease=unknown\n"
    )


def test_hive_list_shows_workers_against_the_limit_without_masters(
    redis: "StoreClient", monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.hive import join_report

    monkeypatch.setattr(cli, "redis_client", lambda: redis)
    monkeypatch.setattr(cli, "now_ms", lambda: 40_000)
    monkeypatch.setattr(cli, "_local_agents", lambda *_: {"box": ["master 1 · fixture", "engineer@aaaaaa-0002"]})
    reports = [
        {"slug": "fixture", "agent": name} for name in ("master@aaaaaa-0001", "master-aaaaaa-0003", "ci@aaaaaa-0004")
    ]
    monkeypatch.setattr(join_report, "live", lambda *_: reports)
    monkeypatch.setattr(join_report, "summary", lambda report: report["agent"])
    registry.update(redis, "box", ["ui=no", "max-agents=4"])
    assert cli.main(["list"]) == 0
    assert "\tworkers=2 of 4 (cap 4)\t" in capsys.readouterr().out.splitlines()[0]


@pytest.mark.feature("hive-worker-count-excludes-slave-seat")
def test_hive_list_leaves_the_slave_seat_out_of_the_workers(
    redis: "StoreClient", monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.hive import join_report

    monkeypatch.setattr(cli, "redis_client", lambda: redis)
    monkeypatch.setattr(cli, "now_ms", lambda: 40_000)
    monkeypatch.setattr(cli, "_local_agents", lambda *_: {"root": ["slave-aaaaaa-0003"]})
    reports = [
        {"slug": "fixture", "agent": name} for name in ("ci@aaaaaa-0001", "master@aaaaaa-0002", "slave@aaaaaa-0004")
    ]
    monkeypatch.setattr(join_report, "live", lambda *_: reports)
    monkeypatch.setattr(join_report, "summary", lambda report: report["agent"])
    registry.update(redis, "root", ["ui=yes", "max-agents=2"])
    assert cli.main(["list"]) == 0
    assert "\tworkers=1 of 2 (cap 2)\t" in capsys.readouterr().out.splitlines()[0]


POD_LIMITS = {
    "memory.max": "6606028800\n",
    "memory.current": "1048576000\n",
    "memory.stat": "anon 943718400\nfile 104857600\ninactive_file 104857600\n",
    "cpu.max": "250000 100000\n",
    "cpu.stat": "usage_usec 9000000\nuser_usec 6000000\n",
}


def limit(cgroup, files):
    for name, text in files.items():
        (cgroup / name).write_text(text)


def test_hive_list_shows_a_pod_hive_within_its_pod_memory_limit(redis, proc, cgroup, monkeypatch, capsys):
    limit(
        cgroup,
        {
            "memory.max": "4404019200\n",
            "memory.current": "2300563456\n",
            "memory.stat": "inactive_file 629370880\n",
        },
    )
    monkeypatch.setattr(headroom.os, "cpu_count", lambda: 16)
    monkeypatch.setattr(cli, "redis_client", lambda: redis)
    monkeypatch.setattr(cli, "now_ms", lambda: 5_000)
    registry.update(redis, "anton-2", ["ui=no"])
    headroom.publish(redis, "anton-2", 5_000, proc)
    assert cli.main(["list"]) == 0
    assert "\tcpus=16\tload5=3.46\tavailable-mb=2606\tpod-limit-mb=4200\t" in capsys.readouterr().out


def test_measure_adds_the_pod_memory_and_cpu_limits_beside_the_node_reading(proc, cgroup, monkeypatch):
    monkeypatch.setattr(headroom.os, "cpu_count", lambda: 8)
    limit(cgroup, POD_LIMITS)
    assert headroom.measure(5, proc) == {
        "cpus": 8,
        "load1": 9.1,
        "load5": 3.456,
        "available_mb": 8000,
        "total_mb": 15625,
        "swap_used_mb": 1000,
        "swap_total_mb": 2000,
        "pod_total_mb": 6300,
        "pod_available_mb": 5400,
        "pod_cpus": 2.5,
        "pod_cpu_usec": 9_000_000,
        "disk_free_gb": 9,
        "disk_floor_gb": 50,
        "agents": {"claude": 0, "codex": 0},
        "sessions": {"claude": [], "codex": []},
        "pending": 0,
        "measured_at": 5,
    }


def test_measure_rounds_pod_memory_down_to_whole_megabytes(proc, cgroup):
    limit(cgroup, {"memory.max": "6607077375\n", "memory.current": "943718400\n", "memory.stat": "inactive_file 0\n"})
    measured = headroom.measure(5, proc)
    assert (measured["pod_total_mb"], measured["pod_available_mb"]) == (6300, 5400)


@pytest.mark.feature("hive-admission-cpu-reservation-floor")
def test_measure_adds_the_pods_own_cpu_request_from_the_downward_api_env(
    proc: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(headroom.CPU_REQUEST_ENV, "15000")
    measured = headroom.measure(5, proc)
    assert measured is not None
    assert measured["pod_cpu_request"] == 15.0


@pytest.mark.feature("hive-admission-cpu-reservation-floor")
def test_measure_keeps_no_cpu_request_without_the_downward_api_env(proc: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(headroom.CPU_REQUEST_ENV, raising=False)
    measured = headroom.measure(5, proc)
    assert measured is not None
    assert "pod_cpu_request" not in measured


@pytest.mark.feature("hive-admission-cpu-reservation-floor")
@pytest.mark.parametrize("value", ["0", "-50", "not-a-number", ""])
def test_measure_keeps_no_cpu_request_on_an_unusable_downward_api_env(
    proc: Path, monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    monkeypatch.setenv(headroom.CPU_REQUEST_ENV, value)
    measured = headroom.measure(5, proc)
    assert measured is not None
    assert "pod_cpu_request" not in measured


@pytest.mark.parametrize(
    ("files", "pod"),
    [
        ({}, {}),
        ({"memory.max": "max\n", "memory.current": "100\n", "cpu.max": "max 100000\n"}, {}),
        (
            {"memory.max": "max\n", "cpu.max": "50000 100000\n", "cpu.stat": "usage_usec 7\n"},
            {"pod_cpus": 0.5, "pod_cpu_usec": 7},
        ),
        (
            {
                "memory.max": "2097152000\n",
                "memory.current": "0\n",
                "memory.stat": "inactive_file 0\n",
                "cpu.max": "max 1\n",
            },
            {"pod_total_mb": 2000, "pod_available_mb": 2000},
        ),
    ],
)
def test_measure_keeps_the_node_reading_alone_for_each_unlimited_pod_resource(proc, cgroup, files, pod):
    limit(cgroup, files)
    measured = headroom.measure(5, proc)
    assert {field: value for field, value in measured.items() if field.startswith("pod_")} == pod
    assert measured["total_mb"] == 15625


@pytest.mark.parametrize(
    "files",
    [
        {"memory.max": "6606028800\n"},
        {"memory.max": "6606028800\n", "memory.current": "lots\n"},
        {"memory.max": "6606028800\n", "memory.current": "0\n"},
        {"memory.max": "6606028800\n", "memory.current": "0\n", "memory.stat": "anon 0\n"},
        {"memory.max": "\n", "memory.current": "0\n"},
        {"cpu.max": "250000\n"},
        {"cpu.max": "many 100000\n"},
        {"cpu.max": "250000 100000\n"},
        {"cpu.max": "250000 100000\n", "cpu.stat": "usage_usec\n"},
    ],
)
def test_measure_is_none_on_an_unreadable_pod_limit(proc, cgroup, files):
    limit(cgroup, files)
    assert headroom.measure(5, proc) is None


@pytest.mark.parametrize(
    ("previous", "load"),
    [
        ({"pod_cpu_usec": 6_000_000, "measured_at": 5_000}, {"pod_load": 0.2}),
        ({"pod_cpu_usec": 9_000_000, "measured_at": 5_000}, {"pod_load": 0.0}),
        ({"pod_cpu_usec": 8_999_000, "measured_at": 19_999}, {"pod_load": 1.0}),
        (None, {}),
        ({"measured_at": 5_000}, {}),
        ({"pod_cpu_usec": 9_000_001, "measured_at": 5_000}, {}),
        ({"pod_cpu_usec": 6_000_000, "measured_at": 20_000}, {}),
        ({"pod_cpu_usec": 6_000_000, "measured_at": 20_001}, {}),
    ],
)
def test_measure_reads_pod_load_from_cpu_time_since_the_previous_reading(proc, cgroup, previous, load):
    limit(cgroup, POD_LIMITS)
    measured = headroom.measure(20_000, proc, previous)
    assert {field: value for field, value in measured.items() if field == "pod_load"} == load


def test_publish_reads_pod_load_against_the_previous_live_reading(redis, proc, cgroup):
    limit(cgroup, POD_LIMITS)
    headroom.publish(redis, "box", 5_000, proc)
    assert "pod_load" not in json.loads(redis.get(headroom.key("box")))
    (cgroup / "cpu.stat").write_text("usage_usec 12000000\n")
    headroom.publish(redis, "box", 20_000, proc)
    assert json.loads(redis.get(headroom.key("box")))["pod_load"] == 0.2


def test_the_cgroup_folder_defaults_to_the_cgroup_v2_mount():
    assert DEFAULT_CGROUP == Path("/sys/fs/cgroup")


STAT = "cpu  600 0 200 1000 100 10 40 50 50 0\ncpu0 600 0 200 1000 100 10 40 50 50 0\n"


def _measured(proc: Path, previous: dict[str, Any] | None = None) -> dict[str, Any]:
    """Measure headroom against the test proc folder, failing when the reading is missing."""
    measured = headroom.measure(20_000, proc, previous)
    assert measured is not None
    return measured


def _published(redis: "StoreClient", hive: str) -> dict[str, Any]:
    """The headroom reading published for a hive."""
    raw = redis.get(headroom.key(hive))
    assert isinstance(raw, (str, bytes))
    return json.loads(raw)


def test_measure_reads_the_node_cpu_ticks_without_used_cpus_on_a_first_reading(
    proc: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(headroom.os, "cpu_count", lambda: 8)
    (proc / "stat").write_text(STAT)
    measured = _measured(proc)
    assert measured["cpu_ticks"] == [900, 2000]
    assert "used_cpus" not in measured


@pytest.mark.parametrize(
    ("previous", "used"),
    [
        ({"cpu_ticks": [500, 1000], "measured_at": 5_000}, {"used_cpus": 3.2}),
        ({"cpu_ticks": [900, 1000], "measured_at": 5_000}, {"used_cpus": 0.0}),
        ({"cpu_ticks": [0, 1999], "measured_at": 5_000}, {"used_cpus": 7200.0}),
        ({"measured_at": 5_000}, {}),
        ({"cpu_ticks": [901, 1000], "measured_at": 5_000}, {}),
        ({"cpu_ticks": [500, 2000], "measured_at": 5_000}, {}),
    ],
)
def test_measure_reads_used_cpus_from_node_ticks_since_the_previous_reading(
    proc: Path, monkeypatch: pytest.MonkeyPatch, previous: dict[str, Any], used: dict[str, float]
) -> None:
    monkeypatch.setattr(headroom.os, "cpu_count", lambda: 8)
    (proc / "stat").write_text(STAT)
    measured = _measured(proc, previous)
    assert {field: value for field, value in measured.items() if field == "used_cpus"} == used


@pytest.mark.feature("hive-admission-guard-own-cpu")
@pytest.mark.parametrize(
    ("previous", "smoothed"),
    [
        (None, None),
        ({"cpu_ticks": [500, 1000], "measured_at": 5_000}, 3.456),
        (
            {"cpu_ticks": [500, 1000], "measured_at": 5_000, "used_cpus5": 9.0},
            9.0 * math.exp(-15_000 / 300_000) + 3.2 * (1 - math.exp(-15_000 / 300_000)),
        ),
        ({"cpu_ticks": [500, 1000], "measured_at": 25_000, "used_cpus5": 9.0}, 9.0),
        ({"measured_at": 5_000, "used_cpus5": 9.0}, None),
    ],
)
def test_measure_smooths_cpu_used_with_the_five_minute_load_time_constant(
    proc: Path, monkeypatch: pytest.MonkeyPatch, previous: dict[str, Any] | None, smoothed: float | None
) -> None:
    monkeypatch.setattr(headroom.os, "cpu_count", lambda: 8)
    (proc / "stat").write_text(STAT)
    measured = _measured(proc, previous)
    assert measured.get("used_cpus5") == (None if smoothed is None else pytest.approx(smoothed))


@pytest.mark.feature("hive-admission-guard-own-cpu")
@pytest.mark.parametrize(("loadavg", "seeded"), [("14.30 14.30 14.30", 14.3), ("40.00 40.00 40.00", 16.0)])
def test_a_fresh_reading_chain_seeds_the_five_minute_cpu_used_from_the_load_so_one_quiet_reading_opens_no_room(
    proc: Path, monkeypatch: pytest.MonkeyPatch, loadavg: str, seeded: float
) -> None:
    from scripts.hive import admission

    monkeypatch.setattr(headroom.os, "cpu_count", lambda: 16)
    (proc / "loadavg").write_text(f"{loadavg} 2/300 4000\n")
    (proc / "stat").write_text(STAT)
    measured = _measured(proc, {"cpu_ticks": [520, 1000], "measured_at": 5_000})
    core = {field: measured[field] for field in ("cpus", "load5", "used_cpus", "used_cpus5")}

    assert core["used_cpus"] == pytest.approx(6.08)
    assert core["used_cpus5"] == pytest.approx(seeded)
    assert admission.room(core).room == 0


@pytest.mark.parametrize("stat", ["", "cpu  x 0 0 0\n"])
def test_measure_keeps_the_load_reading_without_a_readable_cpu_stat(proc: Path, stat: str) -> None:
    (proc / "stat").write_text(stat)
    measured = _measured(proc, {"cpu_ticks": [0, 1], "measured_at": 5_000})
    assert measured["load5"] == 3.456
    assert "cpu_ticks" not in measured and "used_cpus" not in measured


def test_publish_reads_used_cpus_against_the_previous_live_reading(
    redis: "StoreClient", proc: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(headroom.os, "cpu_count", lambda: 16)
    (proc / "stat").write_text(STAT)
    headroom.publish(redis, "box", 5_000, proc)
    assert "used_cpus" not in _published(redis, "box")
    (proc / "stat").write_text("cpu  1100 0 200 1500 100 10 90 0 0 0\n")
    headroom.publish(redis, "box", 20_000, proc)
    assert _published(redis, "box")["used_cpus"] == 8.0
