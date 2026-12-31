from __future__ import annotations

import os
import socket
import struct
from pathlib import Path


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
    links = {f"socket:[{inode}]" for inode in internal}
    try:
        for process in proc.iterdir():
            if not process.name.isdecimal() or process.name == str(pid):
                continue
            if descriptor_links(process / "fd") & links:
                return set()
        current = {link[8:-1] for link in descriptor_links(proc / str(pid) / "fd") if link.startswith("socket:[")}
        return internal if current == sockets else None
    except OSError:
        return None
