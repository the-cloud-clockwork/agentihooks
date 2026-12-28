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
THROWAWAY = [
    f"{AGENT}/containerd",
    "var/lib/kubelet/pods",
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
        # The real sync would save every unsaved file of the machine that runs this test.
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
