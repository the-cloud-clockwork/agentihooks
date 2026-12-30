"""This machine's name and the second its kernel booted, read from ``/proc/stat``'s ``btime`` line. A container shares
its node's kernel, so inside a pod this is the node's boot. Shared by every hive's beat and by the hub watching for an
outage, so a reboot shows the same boot second from both sides."""

import os
import re
import socket
from collections.abc import Mapping
from pathlib import Path

PROC_STAT = Path("/proc/stat")
BOOT_ID = Path("/proc/sys/kernel/random/boot_id")
MACHINE_ENV = "AGENTIHOOKS_MACHINE"
BTIME = re.compile(r"^btime (\d+)$", re.MULTILINE)


def name(environ: Mapping[str, str] = os.environ) -> str:
    """This machine's name: the node the chart names to a pod, else the kernel host name, which in a pod is the
    pod's own name."""
    return environ.get(MACHINE_ENV) or socket.gethostname()


def boot_id(path: Path = BOOT_ID) -> str:
    """The name the kernel gave this boot: the same from every container of a node, new at every boot and untouched
    by a step of the clock, which moves the boot second. Empty while ``path`` cannot be read."""
    try:
        return path.read_text().strip()
    except OSError:
        return ""


def booted_s(path: Path = PROC_STAT) -> int | None:
    """The second, on the wall clock, this machine's kernel started; None while ``path`` cannot be read or carries no
    ``btime`` line."""
    try:
        text = path.read_text()
    except OSError:
        return None
    found = BTIME.search(text)
    return int(found.group(1)) if found else None


def read(environ: Mapping[str, str] = os.environ, path: Path = PROC_STAT) -> tuple[str, int] | None:
    """This machine's name and boot second together, or None while the boot second cannot be read."""
    boot = booted_s(path)
    return (name(environ), boot) if boot is not None else None
