from __future__ import annotations

import os
import socket
import struct
from pathlib import Path

ENDED_STATES = frozenset("ZX")
KERNEL_THREAD = 0x00200000
LISTENING = 0x00010000
LISTINGS = 8


def reply_peer(payload: bytes) -> tuple[int, int] | None:
    if len(payload) < 16:
        raise ValueError("short Unix socket diagnostic")
    family, kind, state, _, inode, _, _ = struct.unpack_from("=BBBBIII", payload)
    offset = 16
    peer = None
    while offset < len(payload):
        if len(payload) - offset < 4:
            raise ValueError("short Unix socket attribute")
        length, attribute = struct.unpack_from("=HH", payload, offset)
        if length < 4 or offset + length > len(payload):
            raise ValueError("invalid Unix socket attribute")
        if attribute == 2:
            if length != 8 or peer is not None:
                raise ValueError("invalid Unix peer attribute")
            peer = struct.unpack_from("=I", payload, offset + 4)[0]
        offset += (length + 3) & ~3
    if family == socket.AF_UNIX and kind == socket.SOCK_STREAM and state == 1 and peer:
        return inode, peer
    return None


def peer_inodes() -> dict[int, int] | None:
    try:
        request = struct.pack("=BBHIIIII", socket.AF_UNIX, 0, 0, 0xFFFFFFFF, 0, 4, 0xFFFFFFFF, 0xFFFFFFFF)
        header = struct.pack("=IHHII", 16 + len(request), 20, 0x301, 1, 0)
        with socket.socket(socket.AF_NETLINK, socket.SOCK_RAW, 4) as channel:
            channel.settimeout(1)
            channel.sendto(header + request, (0, 0))
            peers: dict[int, int] = {}
            for _ in range(128):
                data, _, flags, sender = channel.recvmsg(65536)
                if flags & socket.MSG_TRUNC or sender != (0, 0) or not data:
                    return None
                offset = 0
                while offset < len(data):
                    if len(data) - offset < 16:
                        return None
                    length, kind, flags, sequence, _ = struct.unpack_from("=IHHII", data, offset)
                    if length < 16 or offset + length > len(data) or sequence != 1 or flags & 0x10:
                        return None
                    payload = data[offset + 16 : offset + length]
                    if kind == 3:
                        if payload and (len(payload) < 4 or struct.unpack_from("=i", payload)[0] != 0):
                            return None
                        return peers
                    if kind != 20:
                        return None
                    pair = reply_peer(payload)
                    if pair is not None:
                        inode, peer = pair
                        if inode in peers and peers[inode] != peer:
                            return None
                        peers[inode] = peer
                    offset += (length + 3) & ~3
    except (AttributeError, OSError, ValueError, struct.error):
        return None
    return None


def descriptor_links(folder: Path) -> set[str]:
    with os.scandir(folder) as descriptors:
        return {Path(descriptor.path).readlink().as_posix() for descriptor in descriptors}


def close_on_exec(server: Path, links: set[str]) -> bool:
    for descriptor in (server / "fd").iterdir():
        if descriptor.readlink().as_posix() in links:
            report = (server / "fdinfo" / descriptor.name).read_text()
            if not int(report.partition("flags:")[2].split()[0], 8) & os.O_CLOEXEC:
                return False
    return True


def stat_fields(process: Path) -> list[str]:
    return (process / "stat").read_text(errors="replace").rsplit(")", 1)[1].split()


def cannot_hold(process: Path, server: Path, links: set[str]) -> bool:
    try:
        fields = stat_fields(process)
        ended = fields[0] in ENDED_STATES and int(fields[17]) <= 1
        if ended or int(fields[6]) & KERNEL_THREAD:
            return True
        older = int(fields[19]) < int(stat_fields(server)[19])
        return older and close_on_exec(server, links)
    except (OSError, IndexError, ValueError):
        return not process.exists()


def unix_clients(sockets: set[str], server: Path) -> bool | None:
    rows = [line.split(maxsplit=7) for line in (server / "net/unix").read_text().splitlines()[1:]]
    listening = {row[6] for row in rows if row[6] in sockets and int(row[3], 16) & LISTENING}
    names = {row[7] for row in rows if row[6] in listening and len(row) > 7}
    if any(len(row) > 7 and row[7] in names and row[6] not in listening for row in rows):
        return True
    return False if listening == sockets else None


def held_elsewhere(server: Path, links: set[str], inside: frozenset[str] = frozenset()) -> bool | None:
    seen = {server.name, *inside}
    for _ in range(LISTINGS):
        added = [entry for entry in server.parent.iterdir() if entry.name.isdecimal() and entry.name not in seen]
        if not added:
            return False
        for process in added:
            seen.add(process.name)
            try:
                if descriptor_links(process / "fd") & links:
                    return True
            except OSError:
                if not cannot_hold(process, server, links):
                    return None
    return None


def internal_sockets(pid: int, sockets: set[str], proc: Path) -> set[str] | None:
    peers = peer_inodes()
    if peers is None:
        return None
    internal = {
        str(inode)
        for inode, peer in peers.items()
        if inode != peer and str(inode) in sockets and str(peer) in sockets and peers.get(peer) == inode
    }
    if not internal:
        return set()
    server = proc / str(pid)
    try:
        held = held_elsewhere(server, {f"socket:[{inode}]" for inode in internal})
        if held is not False:
            return set() if held else None
        current = {link[8:-1] for link in descriptor_links(server / "fd") if link.startswith("socket:[")}
        return internal if current == sockets else None
    except OSError:
        return None
