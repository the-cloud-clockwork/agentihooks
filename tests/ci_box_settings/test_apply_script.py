"""The pod's script on a made up host: nsenter and sync are stand-ins that keep a log."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from tests.ci_box_settings.chart import environment, files, program

DROPIN = "var/lib/rancher/k3s/agent/etc/containerd/config-v3.toml.d/50-volatile.toml"
UNITS = "etc/systemd/system"
WRITTEN = {
    "usr/local/etc/ci-box-throwaway": "throwaway",
    "usr/local/etc/ci-box-pod-disk": "pod-disk",
    "usr/local/sbin/ci-box-boot": "ci-box-boot.sh",
    f"{UNITS}/ci-box-boot.service": "ci-box-boot.service",
    f"{UNITS}/ci-box-sweep.service": "ci-box-sweep.service",
    "etc/sysctl.d/95-ci-box.conf": "sysctls",
    "etc/apt/apt.conf.d/96-ci-box-sync": "96-ci-box-sync",
    DROPIN: "50-volatile.toml",
}
NEW = {
    "dirty_background_ratio": 40,
    "dirty_ratio": 60,
    "dirty_expire_centisecs": 360000,
    "dirty_writeback_centisecs": 90000,
    "watermark_boost_factor": 0,
}
OLD = {
    "dirty_background_ratio": 10,
    "dirty_ratio": 20,
    "dirty_expire_centisecs": 3000,
    "dirty_writeback_centisecs": 500,
    "watermark_boost_factor": 15000,
}
RESTART = "timeout 180 systemctl restart k3s-agent.service"
UNSEEN = "overlayfs: Cannot mount volatile when upperdir has an unseen error."
SLEPT = 7
NSENTER = r"""
while [[ "$1" != -- ]]; do shift; done; shift
echo "$*" >> "$FAKE/log"
wants="$CI_BOX_HOST/etc/systemd/system/k3s-agent.service.wants"
dropin="$CI_BOX_HOST/var/lib/rancher/k3s/agent/etc/containerd/config-v3.toml.d/50-volatile.toml"
case "$1 ${2:-}" in
  */bin/containerd*)
    cat > /dev/null
    if [[ "$3" == /dev/stdin ]]; then cat "$FAKE/dump"; else cat "$FAKE/dump-merged"; fi ;;
  "mount -o")
    [[ ! -e "$FAKE/mount-does-nothing" ]] || exit 0
    read -r _ _ _ now _ < "$CI_BOX_PROC/1/mounts"
    alloc="" commit="" atime=relatime
    for option in ${now//,/ } ${3//,/ }; do
      case "$option" in
        noauto_da_alloc) alloc=",$option" ;;
        auto_da_alloc) alloc="" ;;
        commit=5) commit="" ;;
        commit=*) commit=",$option" ;;
        noatime) atime=noatime ;;
        atime) atime=relatime ;;
      esac
    done
    echo "/dev/dm-0 / ext4 rw,$atime$alloc$commit 0 0" > "$CI_BOX_PROC/1/mounts" ;;
  "sync ") cp "$CI_BOX_PROC/sys/vm/dirty_expire_centisecs" "$FAKE/expiry-at-sync" ;;
  "sync -f") exit 1 ;;
  "timeout 180") [[ ! -e "$FAKE/dropin-breaks-the-agent" || ! -e "$dropin" ]] ;;
  "journalctl -kq") cat "$FAKE/kernel" ;;
  "cat /sys/block/loop7/loop/dio") echo 1 ;;
  "df -h") printf 'Size Used Use%%\n296G 6.1G 3%%\n' ;;
  "systemctl enable") mkdir -p "$wants"; ln -sfn /x "$wants/$3" ;;
  "systemctl start") touch "$FAKE/$3.active" ;;
  "systemctl disable") unlink "$wants/$4"; unlink "$FAKE/$4.active" ;;
  "systemctl is-enabled") [[ -L "$wants/$3" ]] && echo enabled ;;
  "systemctl is-active") [[ -e "$FAKE/$3.active" ]] && echo active ;;
esac
"""
DUMP = """[plugins]
  [plugins.'io.containerd.snapshotter.v1.overlayfs']
    root_path = ''
    mount_options = [{}]
  [plugins.'io.containerd.snapshotter.v1.native']
    root_path = 'volatile mount_options'
"""


class Host:
    """The host folders the pod mounts, its kernel files and the log of what was called.

    Its mount options act as on Ubuntu 24.04 without an fstab line: relatime alone keeps noatime.
    """

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.host, self.proc = folder / "host", folder / "proc"
        self.config = folder / "config"
        self.config.mkdir()
        self.data: dict[str, str] = {}
        self.stamp = self.host / "run/ci-box/containerd.sha256"
        for path in WRITTEN:
            (self.host / path).parent.mkdir(parents=True, exist_ok=True)
        (self.host / "run").mkdir()
        (self.proc / "sys/vm").mkdir(parents=True)
        (self.proc / "1").mkdir()
        (self.proc / "1/mounts").write_text("/dev/dm-0 / ext4 rw,relatime 0 0\n")
        for name, value in OLD.items():
            self.sysctl(name).write_text(f"{value}\n")
        (folder / "dump").write_text(DUMP.format("'volatile'"))
        (folder / "dump-merged").write_text(DUMP.format("'volatile'"))
        (folder / "kernel").write_text("")
        self.free(20_000_000)
        program(folder / "bin", "nsenter", NSENTER)
        program(folder / "bin", "sync", 'echo "fsync $*" >> "$FAKE/log"\n')
        program(folder / "bin", "sleep", f"exit {SLEPT}\n")

    def sysctl(self, name: str) -> Path:
        return self.proc / f"sys/vm/{name}"

    def free(self, kilobytes: int, large: str = "0 0 64") -> None:
        """Plant how much memory is free and how many blocks of 1, 2 and 4 MB it holds."""
        zones = [("DMA32", "9 9 9"), ("Normal", large)]
        lines = [f"Node 0, zone {zone} 1 1 1 1 1 1 1 1 {blocks}\n" for zone, blocks in zones]
        (self.proc / "buddyinfo").write_text("".join(lines))
        (self.proc / "meminfo").write_text(f"MemTotal: 65000000 kB\nMemFree: {kilobytes} kB\nCached: 9 kB\n")

    def run(
        self,
        enabled: str = "true",
        root_mount: str = "",
        dropin: str | None = None,
        pod_disk: str = "",
        keep_free: str = "",
        save_root_every: str = "",
    ) -> tuple[bool, list[str], str]:
        """One start of the pod: whether it turned Ready, what it called, what it printed."""
        self.data = files(pod_disk)
        given = environment("ci-node-1", enabled, keep_free, save_root_every)
        given["ROOT_MOUNT"] = root_mount or given["ROOT_MOUNT"]
        if dropin is not None:
            self.data["50-volatile.toml"] = dropin
        for file, text in self.data.items():
            (self.config / file).write_text(text)
        ready, log = self.folder / "ready", self.folder / "log"
        ready.unlink(missing_ok=True)
        log.write_text("")
        done = subprocess.run(
            ["bash", str(self.config / "apply.sh")],
            env=given
            | {
                "PATH": f"{self.folder / 'bin'}:{os.environ['PATH']}",
                "FAKE": str(self.folder),
                "CI_BOX_CONFIG": str(self.config),
                "CI_BOX_HOST": str(self.host),
                "CI_BOX_PROC": str(self.proc),
                "CI_BOX_READY": str(ready),
            },
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        output = done.stdout + done.stderr
        assert ready.exists() == (done.returncode == SLEPT), output
        return ready.exists(), log.read_text().splitlines(), output

    def values(self) -> dict[str, int]:
        return {name: int(self.sysctl(name).read_text()) for name in OLD}

    def options(self) -> str:
        return (self.proc / "1/mounts").read_text().split()[3]

    def tree(self) -> dict[str, tuple[int, str]]:
        """Every file and folder of the host with its time of change and content."""
        return {
            str(path): (
                path.stat().st_mtime_ns,
                path.read_text() if path.is_file() else "",
            )
            for top in (self.host, self.proc)
            for path in [top, *top.rglob("*")]
        }


@pytest.fixture
def host(tmp_path: Path) -> Host:
    return Host(tmp_path)


@pytest.mark.feature("ci-box-settings-applied-and-taken-back")
def test_a_box_turned_on_has_every_setting_when_the_pod_is_ready(host: Host) -> None:
    ready, calls, _ = host.run()
    assert ready
    for path, name in WRITTEN.items():
        assert (host.host / path).read_text() == host.data[name]
    assert os.access(host.host / "usr/local/sbin/ci-box-boot", os.X_OK)
    assert host.values() == NEW
    assert host.options() == "rw,noatime,noauto_da_alloc,commit=60"
    assert calls.count(RESTART) == 1


@pytest.mark.feature("ci-box-settings-applied-and-taken-back")
def test_every_file_is_durable_before_files_may_stay_in_memory(host: Host) -> None:
    _, calls, _ = host.run()
    durable = calls[calls.index(RESTART) - 2].split()
    assert durable[0] == "fsync"
    for path in [*WRITTEN, f"{UNITS}/k3s-agent.service.wants/x"]:
        assert str((host.host / path).parent) in durable
    for path in WRITTEN:
        assert str(host.host / path) in durable
        assert f"fsync {host.host / path}.new" in calls
    enabled = calls.index("systemctl enable ci-box-boot.service")
    (remount,) = [call for call in calls if call.startswith("mount ")]
    assert enabled < calls.index(RESTART) < calls.index("sync") < calls.index(remount)
    assert (host.folder / "expiry-at-sync").read_text().strip() == "3000"


@pytest.mark.feature("ci-box-settings-applied-and-taken-back")
def test_the_agent_restarts_only_when_the_dropin_changed(host: Host) -> None:
    host.run()
    ready, calls, _ = host.run()
    assert ready
    assert not {RESTART, "sync"} & set(calls)
    assert not [call for call in calls if call.startswith("mount ")]
    changed = "version = 3\n# changed\n"
    assert host.run(dropin=changed)[1].count(RESTART) == 1
    assert (host.host / DROPIN).read_text() == changed


@pytest.mark.feature("ci-box-settings-applied-and-taken-back")
def test_a_restart_that_was_cut_off_is_made_up_for(host: Host) -> None:
    host.run()
    host.stamp.unlink()
    ready, calls, _ = host.run()
    assert ready
    assert calls.count(RESTART) == 1


@pytest.mark.feature("ci-box-settings-applied-and-taken-back")
def test_a_dropin_containerd_does_not_read_is_never_written(host: Host) -> None:
    (host.folder / "dump").write_text(DUMP.format(""))
    ready, calls, output = host.run()
    assert not ready
    assert "containerd does not read the volatile setting" in output
    assert not (host.host / DROPIN).exists()
    assert RESTART not in calls
    assert host.values() == OLD


@pytest.mark.feature("ci-box-settings-applied-and-taken-back")
def test_a_dropin_the_box_config_refuses_is_taken_back_without_a_restart(
    host: Host,
) -> None:
    (host.folder / "dump-merged").write_text(DUMP.format(""))
    ready, calls, output = host.run()
    assert not ready
    assert "does not work with this box's own containerd config" in output
    assert not (host.host / DROPIN).exists()
    assert RESTART not in calls


@pytest.mark.feature("ci-box-settings-applied-and-taken-back")
def test_an_agent_that_does_not_come_back_gets_its_old_setting_once(host: Host) -> None:
    (host.folder / "dropin-breaks-the-agent").touch()
    ready, calls, output = host.run()
    assert not ready
    assert calls.count(RESTART) == 2
    assert "did not come back with the containerd setting, taken back" in output
    assert not (host.host / DROPIN).exists()
    assert (host.values(), host.options()) == (OLD, "rw,relatime")
    ready, calls, output = host.run()
    assert not ready
    assert RESTART not in calls
    assert "this box refused the containerd setting" in output
    assert host.run("false")[0]
    (host.folder / "dropin-breaks-the-agent").unlink()
    ready, calls, _ = host.run()
    assert ready
    assert calls.count(RESTART) == 1


@pytest.mark.feature("ci-box-settings-applied-and-taken-back")
def test_a_refused_remount_keeps_the_pod_from_ready(host: Host) -> None:
    (host.folder / "mount-does-nothing").touch()
    ready, _, output = host.run()
    assert not ready
    assert "/ is not mounted with noauto_da_alloc,commit=60,noatime" in output


@pytest.mark.feature("ci-box-settings-applied-and-taken-back")
@pytest.mark.parametrize(
    ("wanted", "mounted"),
    [
        ("commit=60,noatime", "rw,noatime,commit=60"),
        ("noauto_da_alloc", "rw,relatime,noauto_da_alloc"),
        ("auto_da_alloc,commit=5,relatime", "rw,relatime"),
    ],
)
def test_an_option_taken_out_or_set_to_its_default_is_gone(host: Host, wanted: str, mounted: str) -> None:
    host.run()
    assert host.run("true", wanted)[0]
    assert host.options() == mounted


@pytest.mark.feature("ci-box-settings-applied-and-taken-back")
def test_a_box_turned_off_is_back_at_its_defaults(host: Host) -> None:
    host.run()
    ready, calls, _ = host.run("false")
    assert ready
    assert not [path for path in WRITTEN if (host.host / path).exists()]
    assert host.values() == OLD
    assert host.options() == "rw,relatime"
    order = [
        "mount -o remount,auto_da_alloc,commit=5,atime,relatime /",
        RESTART,
        "sync",
        "systemctl disable --now ci-box-boot.service",
    ]
    assert [call for call in calls if call in order] == order
    before = host.tree()
    ready, calls, _ = host.run("false")
    assert ready
    assert set(calls) == {"systemctl is-enabled ci-box-boot.service"}
    assert host.tree() == before


@pytest.mark.feature("ci-box-settings-applied-and-taken-back")
def test_a_box_turned_off_after_a_boot_without_its_step_restarts_too(
    host: Host,
) -> None:
    host.run()
    host.stamp.unlink()
    ready, calls, _ = host.run("false")
    assert ready
    assert calls.count(RESTART) == 1


@pytest.mark.feature("ci-box-settings-applied-and-taken-back")
def test_a_box_that_was_never_on_is_not_changed_at_all(host: Host) -> None:
    before = host.tree()
    ready, calls, _ = host.run("false")
    assert ready
    assert set(calls) == {"systemctl is-enabled ci-box-boot.service"}
    assert host.tree() == before


@pytest.mark.feature("ci-box-settings-applied-and-taken-back")
def test_an_unread_drive_error_is_cleared_and_named(host: Host) -> None:
    ready, calls, output = host.run()
    assert ready
    assert "sync -f /" not in calls
    assert "DRIVE WRITE ERROR" not in output
    (host.folder / "kernel").write_text(f"kernel: {UNSEEN}\n")
    ready, calls, output = host.run()
    assert ready
    assert calls.count("sync -f /") == 1
    assert "DRIVE WRITE ERROR" in output


@pytest.mark.feature("ci-box-settings-applied-and-taken-back")
def test_new_host_files_of_others_are_synced_too(host: Host) -> None:
    (young,) = [call for call in host.run()[1] if call.startswith("find ")]
    assert young == ("find /etc /usr/local /var/lib/rancher/k3s/data -xdev -type f -mmin -20 -exec sync {} +")


@pytest.mark.feature("ci-box-pod-folder-on-its-own-disk")
def test_the_pod_says_where_the_pod_folder_is(host: Host) -> None:
    def said(pod_disk: str) -> str:
        ready, _, output = host.run(pod_disk=pod_disk)
        assert ready
        (line,) = [text for text in output.splitlines() if text.startswith("pod folder")]
        return line

    assert said("") == "pod folder: plain"
    assert said("300G") == (
        "pod folder: plain, its disk of 300G did not come at the last boot or waits for the next one"
    )
    with (host.proc / "1/mounts").open("a") as mounts:
        mounts.write("/dev/loop7 /var/lib/kubelet/pods ext4 rw,noatime 0 0\n")
    assert said("300G") == "pod folder: own disk /dev/loop7, direct I/O 1, size 296G, used 6.1G (3%)"


@pytest.mark.feature("ci-box-keeps-memory-free")
@pytest.mark.parametrize(
    ("enabled", "keep", "free", "large", "dropped"),
    [
        ("true", "8G", 7_999_999, "0 0 64", True),
        ("true", "8G", 8_000_000, "0 0 64", False),
        ("true", "8G", 8_000_000, "56 100 0", False),
        ("true", "8G", 8_000_000, "55 100 0", True),
        ("true", "", 1, "0 0 0", False),
        ("false", "8G", 1, "0 0 0", False),
    ],
)
def test_saved_files_leave_memory_only_below_the_floor(
    host: Host, enabled: str, keep: str, free: int, large: str, dropped: bool
) -> None:
    host.free(free, large)
    assert host.run(enabled, keep_free=keep)[0]
    drop = host.proc / "sys/vm/drop_caches"
    assert (drop.read_text() if drop.exists() else "") == ("1\n" if dropped else "")


@pytest.mark.feature("ci-box-saves-the-disk-of-a-hive")
def test_a_box_that_saves_its_root_disk_goes_back_to_short_timers_when_the_pod_ends(host: Host) -> None:
    ready, calls, output = host.run(save_root_every="30")
    assert ready
    assert calls.count("sync -f /") == 1
    assert output.index("the values of sysctls\n") < output.index("the values of sysctl-defaults\n")
    assert host.values() == OLD
    ready, calls, _ = host.run("false", save_root_every="30")
    assert ready
    assert "sync -f /" not in calls
