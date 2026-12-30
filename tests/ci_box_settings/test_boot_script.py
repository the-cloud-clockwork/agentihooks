"""The boot step of a CI box, run on a made up root folder."""

from __future__ import annotations

import os
import subprocess
from hashlib import sha256
from pathlib import Path

import pytest

from tests.ci_box_settings.chart import files, program

AGENT = "var/lib/rancher/k3s/agent"
LIST = "usr/local/etc/ci-box-throwaway"
SWITCH = "usr/local/etc/ci-box-pod-disk"
PODS = "var/lib/kubelet/pods"
THROWAWAY = [
    f"{AGENT}/containerd",
    PODS,
    "var/lib/cni/networks",
    "var/lib/cni/results",
    "var/lib/cni/flannel",
    "var/cache/ci/packages",
]
KEPT = [
    "etc/rancher/node/password",
    f"{AGENT}/client-kubelet.key",
    f"{AGENT}/etc/containerd/config.toml",
    "var/lib/rancher/k3s/storage/pvc-1/data",
    "var/lib/shared-data/file",
]


class Box:
    """A root folder with CI state, files to keep and a stand-in systemctl."""

    def __init__(self, folder: Path) -> None:
        self.root = folder / "root"
        self.bin = folder / "bin"
        self.mounts = folder / "mountinfo"
        self.mounts.write_text("")
        self.script = folder / "ci-box-boot.sh"
        data = files()
        self.script.write_text(data["ci-box-boot.sh"])
        self.dropin = data["50-volatile.toml"]
        self.write(LIST, data["throwaway"])
        dropins = f"{AGENT}/etc/containerd/config-v3.toml.d"
        self.write(f"{dropins}/50-volatile.toml", self.dropin)
        self.fill()
        for path in KEPT:
            self.write(path, "keep")
        program(
            self.bin,
            "systemctl",
            f'[[ "$1" != is-system-running ]] || {{ echo "$STATE"; exit 1; }}\necho "$*" >> "{folder}/systemctl"\n',
        )
        program(self.bin, "sync", f'echo "sync $*" >> "{folder}/sync"\n')

    def write(self, path: str, text: str) -> None:
        (self.root / path).parent.mkdir(parents=True, exist_ok=True)
        (self.root / path).write_text(text)

    def fill(self) -> None:
        for path in THROWAWAY:
            self.write(f"{path}/deep/file", "ci")
        self.write(f"{AGENT}/containerd/containerd.log", "log")

    def run(self, step: str, state: str = "running") -> str:
        done = subprocess.run(
            ["bash", str(self.script), step],
            env={
                "PATH": f"{self.bin}:{os.environ['PATH']}",
                "CI_BOX_ROOT": str(self.root),
                "CI_BOX_MOUNTS": str(self.mounts),
                "STATE": state,
            },
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        assert done.returncode == 0, done.stderr
        self.errors = done.stderr
        return done.stdout

    def present(self) -> list[str]:
        return [path for path in THROWAWAY if (self.root / path).exists()]

    def aside(self) -> list[Path]:
        return sorted(self.root.rglob("*.old-*"))

    def kept(self) -> bool:
        return all((self.root / path).read_text() == "keep" for path in KEPT)

    @property
    def clean(self) -> Path:
        return self.root / "var/lib/ci-box/clean"


@pytest.fixture
def box(tmp_path: Path) -> Box:
    return Box(tmp_path)


@pytest.mark.feature("ci-box-drops-its-ci-state-after-an-unclean-stop")
def test_a_power_cut_sets_the_ci_state_aside_and_keeps_the_rest(box: Box) -> None:
    assert "unclean shutdown" in box.run("start")
    assert box.present() == []
    assert len(box.aside()) == len(THROWAWAY)
    assert box.kept()
    (log,) = (box.root / "var/lib/ci-box").glob("containerd-before-*.log")
    assert log.read_text() == "log"
    stamp = (box.root / "run/ci-box/containerd.sha256").read_text().split()[0]
    assert stamp == sha256(box.dropin.encode()).hexdigest()
    started = (box.root.parent / "systemctl").read_text()
    assert started == "start --no-block ci-box-sweep.service\n"


@pytest.mark.feature("ci-box-drops-its-ci-state-after-an-unclean-stop")
def test_the_sweep_removes_only_what_was_set_aside(box: Box) -> None:
    box.run("start")
    box.fill()
    box.run("sweep")
    assert box.aside() == []
    assert box.present() == THROWAWAY
    assert box.kept()


@pytest.mark.feature("ci-box-drops-its-ci-state-after-an-unclean-stop")
def test_a_clean_shutdown_keeps_the_images_for_one_boot(box: Box) -> None:
    box.run("start")
    box.fill()
    saved = box.root.parent / "sync"
    saved.unlink(missing_ok=True)
    box.run("stop", state="stopping")
    assert saved.read_text().splitlines() == ["sync ", f"sync {box.clean} {box.clean.parent}"]
    assert box.clean.exists()
    assert "clean shutdown, images kept" in box.run("start")
    assert box.present() == THROWAWAY
    assert not box.clean.exists()
    assert "unclean shutdown" in box.run("start")


@pytest.mark.feature("ci-box-drops-its-ci-state-after-an-unclean-stop")
def test_a_stop_by_hand_is_no_clean_shutdown(box: Box) -> None:
    box.run("start")
    box.run("stop", state="running")
    assert not box.clean.exists()


@pytest.mark.feature("ci-box-drops-its-ci-state-after-an-unclean-stop")
def test_the_first_install_on_a_live_box_moves_nothing(box: Box) -> None:
    (box.root / "run/k3s/containerd").mkdir(parents=True)
    assert "nothing set aside" in box.run("start")
    assert box.present() == THROWAWAY
    assert not (box.root / "run/ci-box/containerd.sha256").exists()


@pytest.mark.feature("ci-box-drops-its-ci-state-after-an-unclean-stop")
def test_an_empty_list_of_folders_is_an_error_not_a_clean_start(box: Box) -> None:
    box.write(LIST, "")
    with pytest.raises(AssertionError, match="list of folders to drop is empty"):
        box.run("start")
    with pytest.raises(AssertionError, match="list of folders to drop is empty"):
        box.run("stop", state="stopping")
    assert not box.clean.exists()


@pytest.mark.feature("ci-box-drops-its-ci-state-after-an-unclean-stop")
@pytest.mark.parametrize("inside", ["", "/deep"])
def test_a_folder_with_a_mount_point_is_left_alone(box: Box, inside: str) -> None:
    held = "var/lib/kubelet/pods"
    line = "36 35 252:0 /x {} rw,relatime shared:1 - ext4 /dev/dm-0 rw\n"
    box.mounts.write_text(line.format(f"{box.root / held}{inside}"))
    box.run("start")
    assert box.present() == [held]
    old = box.root / "var/lib/cni/networks.old-1"
    (old / "live").mkdir(parents=True)
    (old / "live/file").write_text("volume")
    box.mounts.write_text(line.format(old / "live"))
    box.run("sweep")
    assert box.aside() == [old]
    assert (old / "live/file").read_text() == "volume"


@pytest.fixture
def disk(box: Box) -> Box:
    """A box whose switch asks for a pod disk, with stand-ins for the commands that make it."""
    log, broken = box.root.parent / "commands", box.root.parent / "broken"
    broken.write_text("")
    record = f'echo "${{0##*/}} $*" >> "{log}"\n[[ "$(< "{broken}")" != "${{0##*/}}" ]] || exit 1\n'
    stand_ins = {
        "fallocate": record,
        "mke2fs": record,
        "mount": f'{record}mkdir "${{@: -1}}/lost+found"\n',
        "umount": record,
        "losetup": f"""{record}case "$1" in
  --find) [[ "$(< "{broken}")" != hang ]] || exec sleep 60; echo /dev/loop7 ;;
  -n) echo /dev/loop7 ;;
esac
""",
        "timeout": f'{record}shift 3\nexec /usr/bin/timeout 2 "$@"\n',
    }
    for name, text in stand_ins.items():
        program(box.bin, name, text)
    box.write("sys/block/loop7/loop/dio", "1\n")
    box.write(SWITCH, "1G\n")
    return box


def commands(box: Box) -> list[str]:
    return (box.root.parent / "commands").read_text().splitlines()


def left_plain(box: Box) -> None:
    """The plain folder is there and empty, the file is gone, and the boot step went on to its end."""
    assert "POD DISK FAILED: the pod folder stays on /" in box.errors
    assert (box.root / PODS).is_dir()
    assert list((box.root / PODS).iterdir()) == []
    assert not (box.root / "var/lib/ci-box/pods.img").exists()
    assert (box.root.parent / "systemctl").read_text() == "start --no-block ci-box-sweep.service\n"
    assert box.kept()


@pytest.mark.feature("ci-box-pod-folder-on-its-own-disk")
@pytest.mark.parametrize("clean", [True, False])
def test_the_pod_folder_gets_a_new_disk_at_every_boot(disk: Box, clean: bool) -> None:
    if clean:
        disk.write("var/lib/ci-box/clean", "")
    image = disk.root / "var/lib/ci-box/pods.img"
    assert "pod folder on a disk of its own, 1G on /dev/loop7" in disk.run("start")
    assert commands(disk)[1:] == [
        f"fallocate -l 1G {image}",
        f"mke2fs -q -F -t ext4 -m 0 -b 4096 -g 4096 -i 32768 -O ^has_journal -E lazy_itable_init=1,nodiscard {image}",
        f"losetup --find --show --direct-io=on --sector-size 4096 {image}",
        f"mount -t ext4 -o noatime,nobarrier,noauto_da_alloc,noinit_itable,nodiscard /dev/loop7 {disk.root / PODS}",
        "losetup -d /dev/loop7",
    ]
    assert image.stat().st_size == 1 << 30
    assert image.stat().st_mode & 0o777 == 0o600
    assert list((disk.root / PODS).iterdir()) == []
    assert (disk.root / PODS).stat().st_mode & 0o777 == 0o750
    disk.run("sweep")
    assert disk.aside() == []
    assert disk.kept()


@pytest.mark.feature("ci-box-pod-folder-on-its-own-disk")
@pytest.mark.parametrize("broken", ["fallocate", "mke2fs", "losetup", "mount", "hang"])
def test_a_step_that_fails_or_hangs_leaves_the_plain_folder(disk: Box, broken: str) -> None:
    (disk.root.parent / "broken").write_text(broken)
    assert "pod folder on a disk of its own" not in disk.run("start")
    left_plain(disk)


@pytest.mark.feature("ci-box-pod-folder-on-its-own-disk")
def test_a_device_without_direct_io_leaves_the_plain_folder(disk: Box) -> None:
    disk.write("sys/block/loop7/loop/dio", "0\n")
    disk.run("start")
    left_plain(disk)
    assert commands(disk)[-1] == "losetup -d /dev/loop7"
    assert not [call for call in commands(disk) if call.startswith("mount ")]


@pytest.mark.feature("ci-box-pod-folder-on-its-own-disk")
def test_a_box_without_the_switch_keeps_its_folder_and_gets_its_space_back(disk: Box) -> None:
    disk.write(SWITCH, "\n")
    disk.write("var/lib/ci-box/pods.img", "old")
    disk.write("var/lib/ci-box/clean", "")
    disk.run("start")
    assert not (disk.root.parent / "commands").exists()
    assert not (disk.root / "var/lib/ci-box/pods.img").exists()
    assert (disk.root / PODS / "deep/file").read_text() == "ci"


@pytest.mark.feature("ci-box-pod-folder-on-its-own-disk")
def test_a_mount_that_is_already_there_is_never_taken_down(disk: Box) -> None:
    disk.mounts.write_text(f"36 35 7:7 / {disk.root / PODS} rw shared:1 - ext4 /dev/loop3 rw\n")
    disk.run("start")
    assert not (disk.root.parent / "commands").exists()
    assert (disk.root / PODS / "deep/file").read_text() == "ci"
