"""The named hosts of the ssh settings, read as text: the name that logs in to an address, and the address of a name.
What stands below a Match line counts for no name, since only ssh can weigh its conditions."""

import re
import shlex
from collections.abc import Iterator
from dataclasses import dataclass
from fnmatch import fnmatchcase
from glob import glob
from pathlib import Path

PORT = 22
DEPTH = 16
STATEMENT = re.compile(r"\s*([A-Za-z]+)(?:\s*=\s*|\s+)(\S.*)")


@dataclass(frozen=True)
class Statement:
    hosts: tuple[str, ...]
    keyword: str
    values: tuple[str, ...]


@dataclass(frozen=True)
class Named:
    address: str
    port: int
    user: str | None
    key: str | None


def _words(text: str) -> tuple[str, ...]:
    try:
        return tuple(shlex.split(text, comments=True))
    except ValueError:
        return ()


def _statements(path: Path, folder: Path, hosts: tuple[str, ...], depth: int) -> Iterator[Statement]:
    try:
        lines = path.read_text(errors="replace").splitlines()
    except OSError:
        return
    for line in lines:
        found = STATEMENT.match(line)
        keyword, values = (found[1].lower(), _words(found[2])) if found else ("", ())
        if keyword == "host":
            hosts = values
        elif keyword == "match":
            hosts = ()
        elif keyword == "include" and depth < DEPTH:
            for pattern in values:
                for included in sorted(glob(str(folder / Path(pattern).expanduser()))):
                    yield from _statements(Path(included), folder, hosts, depth + 1)
        elif values:
            yield Statement(hosts, keyword, values)


def _read(config: Path) -> list[Statement]:
    return list(_statements(config, config.parent, ("*",), 0))


def _covers(hosts: tuple[str, ...], name: str) -> bool:
    if any(host.startswith("!") and fnmatchcase(name, host[1:]) for host in hosts):
        return False
    return any(fnmatchcase(name, host) for host in hosts)


def _named(statements: list[Statement], name: str) -> Named:
    first: dict[str, str] = {}
    for statement in statements:
        if _covers(statement.hosts, name):
            first.setdefault(statement.keyword, statement.values[0])
    port = first.get("port", "")
    address = first.get("hostname", name).replace("%h", name).lower()
    return Named(address, int(port) if port.isdecimal() else PORT, first.get("user"), first.get("identityfile"))


def _names(statements: list[Statement]) -> list[str]:
    """ssh matches a name by its case and a target URL loses it, so a name with a capital letter is left out."""
    hosts = (host for statement in statements for host in statement.hosts)
    return [host for host in dict.fromkeys(hosts) if not re.search(r"[*?!A-Z]", host)]


def behind(name: str, config: Path) -> Named | None:
    """What the settings say of a host they name, or nothing for any other host."""
    statements = _read(config)
    return _named(statements, name) if name in _names(statements) else None


def name_of(address: str, user: str | None, config: Path) -> str | None:
    """The name that logs in to the plain ssh port of an address as the user: one that brings a key the address alone
    does not get, before any other."""
    statements = _read(config)
    bare = _named(statements, address)
    fitting = {
        name: found
        for name in _names(statements)
        if name != address
        and (found := _named(statements, name)).address == address
        and found.port == PORT
        and found.user in (None, user)
    }
    return min(fitting, key=lambda name: fitting[name].key in (None, bare.key), default=None)
