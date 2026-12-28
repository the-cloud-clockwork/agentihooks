"""The Docker sidecar keeps its data on a disk of its own when its switch is on."""

import re
import signal
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import pytest

SIDECAR = Path(__file__).resolve().parents[2] / "docker/ci-docker/Dockerfile"
MOUNT_OPTIONS = "noatime,nobarrier,noauto_da_alloc,noinit_itable,discard"


def _wait_for(ready: Callable[[], bool]) -> None:
    deadline = time.monotonic() + 30
    while not ready():
        assert time.monotonic() < deadline
        time.sleep(0.01)


@dataclass
class Sidecar:
    folder: Path

    @property
    def data(self) -> Path:
        return self.folder / "data"

    @property
    def running(self) -> Path:
        return self.folder / "running"

    def start(self, *signals: signal.Signals, code: int = 0, boot: str = "first", **env: str) -> list[list[str]]:
        return self.start_with(env, *signals, code=code, boot=boot)

    def start_with(
        self, env: dict[str, str], *signals: signal.Signals, code: int = 0, boot: str = "first"
    ) -> list[list[str]]:
        log = self.folder / "log"
        log.write_text("")
        self.running.unlink(missing_ok=True)
        with subprocess.Popen(
            [
                "sh",
                self.folder / "own-disk.sh",
                "dockerd",
                f"--data-root={self.data}",
                "--mtu=1230",
            ],
            env={
                "PATH": f"{self.folder / 'bin'}:/usr/bin:/bin",
                "LOG": str(log),
                "BOOT": boot,
                "RUNNING": str(self.running),
                "STAYS": "1" if signals else "",
                **env,
            },
        ) as script:
            for number in signals:
                _wait_for(self.running.exists)
                self.running.unlink()
                script.send_signal(number)
            assert script.wait(timeout=30) == code
        return [line.split() for line in log.read_text().splitlines() if "mknod" not in line]


@pytest.fixture
def sidecar(tmp_path: Path) -> Sidecar:
    (script,) = re.findall(
        r"^COPY --chmod=0755 <<'SCRIPT' /usr/local/bin/own-disk\.sh\n(.*?)^SCRIPT$",
        SIDECAR.read_text(),
        re.MULTILINE | re.DOTALL,
    )
    (tmp_path / "own-disk.sh").write_text(script)
    commands = tmp_path / "bin"
    commands.mkdir()
    record = '#!/bin/sh\necho "${0##*/} $*" >> "$LOG"\n'
    stand_ins = {
        "dockerd-entrypoint.sh": f"""{record}[ -n "$STAYS" ] || exit "${{DOCKER_CODE:-0}}"
heard() {{ echo "docker hears $1" >> "$LOG"; }}
trap 'heard TERM; exit "${{DOCKER_CODE:-0}}"' TERM
trap 'heard HUP; echo $$ > "$RUNNING"' HUP
trap 'heard USR1; echo $$ > "$RUNNING"' USR1
echo $$ > "$RUNNING.pid"
echo $$ > "$RUNNING"
while :; do sleep 0.05; done
""",
        "drop-disk": f"""{record}kill -0 "$(/bin/cat "$RUNNING.pid")" && echo "docker still runs" >> "$LOG"
exit "${{DROP_CODE:-0}}"
""",
        "mke2fs": record,
        "mknod": record,
        "losetup": f'{record}[ "$1" = -d ] || echo /dev/loop7\n',
        "mount": f'{record}exit "${{MOUNT_CODE:-0}}"\n',
        "cat": """#!/bin/sh
case "$1" in
  /proc/sys/kernel/random/boot_id) echo "$BOOT" ;;
  /sys/block/loop7/loop/dio) echo "${DIRECT:-1}" ;;
  *) exec /bin/cat "$@" ;;
esac
""",
    }
    for name, text in stand_ins.items():
        (commands / name).write_text(text)
        (commands / name).chmod(0o755)
    return Sidecar(tmp_path)


def _daemon(sidecar: Sidecar) -> list[str]:
    return [
        "dockerd-entrypoint.sh",
        "dockerd",
        f"--data-root={sidecar.data}",
        "--mtu=1230",
    ]


@pytest.mark.feature("ci-docker-keeps-its-data-on-a-disk-of-its-own")
def test_the_image_starts_through_the_script() -> None:
    assert SIDECAR.read_text().endswith('\nENTRYPOINT ["own-disk.sh"]\n')


@pytest.mark.feature("ci-docker-keeps-its-data-on-a-disk-of-its-own")
@pytest.mark.parametrize("env", [{}, *({"DOCKER_OWN_DISK": v} for v in ("", "0", "true"))])
def test_without_the_switch_the_daemon_starts_as_the_docker_image_does(sidecar: Sidecar, env: dict[str, str]) -> None:
    assert sidecar.start_with(env) == [_daemon(sidecar)]
    assert not sidecar.data.exists()


@pytest.mark.feature("ci-docker-keeps-its-data-on-a-disk-of-its-own")
@pytest.mark.parametrize(
    "nodes, node, own",
    [
        ("ci-node-002", "ci-node-002", True),
        ("ci-node-002 ci-node-003", "ci-node-003", True),
        ("ci-node-002 ci-node-003", "ci-node-004", False),
        ("ci-node-0021", "ci-node-002", False),
        ("", "ci-node-002", False),
        ("", "", False),
        ("ci-node-002", "", False),
    ],
)
def test_only_a_box_on_the_list_gets_the_disk(sidecar: Sidecar, nodes: str, node: str, own: bool) -> None:
    calls = sidecar.start(DOCKER_OWN_DISK_NODES=nodes, NODE_NAME=node)
    assert calls[-1] == _daemon(sidecar)
    assert [call[0] for call in calls[:-1]] == (["mke2fs", "losetup", "mount", "losetup"] if own else [])


@pytest.mark.feature("ci-docker-keeps-its-data-on-a-disk-of-its-own")
def test_the_switch_mounts_a_new_disk_over_the_data_root(sidecar: Sidecar) -> None:
    disk = sidecar.data / "disk.img"
    mke2fs, attach, mount, release, daemon = sidecar.start(DOCKER_OWN_DISK="1")
    assert mke2fs == [
        *("mke2fs", "-q", "-F", "-t", "ext4", "-m", "0", "-b", "4096"),
        *("-g", "4096", "-i", "32768"),
        *("-O", "^has_journal", "-E", "lazy_itable_init=1,nodiscard", str(disk)),
    ]
    assert attach == [
        *("losetup", "--find", "--show", "--direct-io=on"),
        *("--sector-size", "4096", str(disk)),
    ]
    assert mount == [
        *("mount", "-t", "ext4", "-o", MOUNT_OPTIONS, "/dev/loop7", str(sidecar.data)),
    ]
    assert release == ["losetup", "-d", "/dev/loop7"]
    assert daemon == _daemon(sidecar)
    assert disk.stat().st_size == 100 * 2**30
    assert disk.stat().st_blocks == 0


@pytest.mark.feature("ci-docker-keeps-its-data-on-a-disk-of-its-own")
def test_a_disk_without_direct_io_ends_the_sidecar(sidecar: Sidecar) -> None:
    calls = sidecar.start(code=1, DOCKER_OWN_DISK="1", DIRECT="0")
    assert [call[:2] for call in calls[1:]] == [
        ["losetup", "--find"],
        ["losetup", "-d"],
    ]


@pytest.mark.feature("ci-docker-keeps-its-data-on-a-disk-of-its-own")
@pytest.mark.parametrize(
    "env, volatile",
    [
        ({"DOCKER_OWN_DISK": "1"}, False),
        ({"DOCKER_OWN_DISK": "1", "DOCKER_OVERLAY_VOLATILE": "0"}, False),
        ({"DOCKER_OWN_DISK": "1", "DOCKER_OVERLAY_VOLATILE": "1"}, True),
        ({"DOCKER_OVERLAY_VOLATILE": "1"}, False),
    ],
)
def test_the_volatile_switch_alone_picks_the_other_daemon(
    sidecar: Sidecar, env: dict[str, str], volatile: bool
) -> None:
    """Docker's entrypoint starts the first dockerd of its PATH. Layers on the box's own file
    system never get the switch: they are not formatted anew after a power cut."""
    entrypoint = sidecar.folder / "bin/dockerd-entrypoint.sh"
    entrypoint.write_text('#!/bin/sh\necho "$PATH" > "$LOG.path"\n')
    sidecar.start_with(env)
    first = (sidecar.folder / "log.path").read_text().split(":")[0]
    assert (first == "/usr/local/libexec/volatile") is volatile
    assert " /usr/local/libexec/volatile/dockerd\n" in SIDECAR.read_text()


@pytest.mark.feature("ci-docker-keeps-its-data-on-a-disk-of-its-own")
def test_size_and_mount_options_come_from_the_pod(sidecar: Sidecar) -> None:
    _, _, mount, _, _ = sidecar.start(DOCKER_OWN_DISK="1", DOCKER_DISK_SIZE="1G", DOCKER_DISK_MOUNT_OPTIONS="noatime")
    assert (sidecar.data / "disk.img").stat().st_size == 2**30
    assert mount[4] == "noatime"


@pytest.mark.feature("ci-docker-keeps-its-data-on-a-disk-of-its-own")
def test_a_restart_keeps_the_disk_and_a_new_boot_makes_a_new_one(
    sidecar: Sidecar,
) -> None:
    disk = sidecar.data / "disk.img"
    sidecar.start(DOCKER_OWN_DISK="1")
    disk.write_text("images")
    restarted = sidecar.start(DOCKER_OWN_DISK="1")
    mounted = ["losetup", "mount", "losetup", "dockerd-entrypoint.sh"]
    assert [call[0] for call in restarted] == mounted
    assert disk.read_text() == "images"
    rebooted = sidecar.start(DOCKER_OWN_DISK="1", boot="second")
    assert [call[0] for call in rebooted] == ["mke2fs", *mounted]
    assert disk.stat().st_blocks == 0


@pytest.mark.feature("ci-docker-keeps-its-data-on-a-disk-of-its-own")
def test_a_failed_mount_ends_the_sidecar(sidecar: Sidecar) -> None:
    calls = sidecar.start(code=32, DOCKER_OWN_DISK="1", MOUNT_CODE="32")
    assert calls[-2][0] == "mount"
    assert calls[-1] == ["losetup", "-d", "/dev/loop7"]


def _alive(pid: str) -> bool:
    try:
        state = Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()[0]
    except (FileNotFoundError, ProcessLookupError):
        return False
    return state != "Z"


@pytest.mark.feature("ci-docker-keeps-its-data-on-a-disk-of-its-own")
@pytest.mark.parametrize("number", [signal.SIGTERM, signal.SIGINT])
def test_the_signal_that_ends_the_pod_drops_the_disk_and_then_ends_docker(
    sidecar: Sidecar, number: signal.Signals
) -> None:
    calls = sidecar.start(number, DOCKER_OWN_DISK="1")
    assert calls[-3:] == [
        _daemon(sidecar),
        ["drop-disk", "/dev/loop7", str(sidecar.data)],
        ["docker", "still", "runs"],
    ]
    docker = (sidecar.folder / "running.pid").read_text().strip()
    _wait_for(lambda: not _alive(docker))


@pytest.mark.feature("ci-docker-keeps-its-data-on-a-disk-of-its-own")
def test_a_start_after_a_dropped_disk_makes_a_new_one(sidecar: Sidecar) -> None:
    sidecar.start(signal.SIGTERM, DOCKER_OWN_DISK="1")
    again = sidecar.start(DOCKER_OWN_DISK="1")
    assert [call[0] for call in again] == [
        *("mke2fs", "losetup", "mount", "losetup", "dockerd-entrypoint.sh"),
    ]


@pytest.mark.feature("ci-docker-keeps-its-data-on-a-disk-of-its-own")
def test_a_disk_that_cannot_be_dropped_leaves_the_end_to_docker(
    sidecar: Sidecar,
) -> None:
    calls = sidecar.start(signal.SIGTERM, code=4, DOCKER_OWN_DISK="1", DROP_CODE="1", DOCKER_CODE="4")
    assert calls[-3][0] == "drop-disk"
    assert calls[-1] == ["docker", "hears", "TERM"]


@pytest.mark.feature("ci-docker-keeps-its-data-on-a-disk-of-its-own")
def test_with_the_drop_switched_off_docker_hears_the_signal_itself(
    sidecar: Sidecar,
) -> None:
    calls = sidecar.start(
        signal.SIGTERM,
        code=4,
        DOCKER_OWN_DISK="1",
        DOCKER_DISK_DROP="0",
        DOCKER_CODE="4",
    )
    assert calls[-2:] == [_daemon(sidecar), ["docker", "hears", "TERM"]]


@pytest.mark.feature("ci-docker-keeps-its-data-on-a-disk-of-its-own")
def test_docker_ending_by_itself_gives_its_code_and_keeps_the_disk(
    sidecar: Sidecar,
) -> None:
    calls = sidecar.start(code=3, DOCKER_OWN_DISK="1", DOCKER_CODE="3")
    assert calls[-1] == _daemon(sidecar)
    assert "mke2fs" not in [call[0] for call in sidecar.start(DOCKER_OWN_DISK="1")]


@pytest.mark.feature("ci-docker-keeps-its-data-on-a-disk-of-its-own")
def test_other_signals_reach_docker_and_it_runs_on(sidecar: Sidecar) -> None:
    calls = sidecar.start(signal.SIGHUP, signal.SIGUSR1, signal.SIGTERM, DOCKER_OWN_DISK="1")
    assert calls[-4:-2] == [["docker", "hears", "HUP"], ["docker", "hears", "USR1"]]
    assert calls[-2][0] == "drop-disk"
