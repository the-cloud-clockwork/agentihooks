"""The secret that keeps the servers of one home to its own sessions where another home shares the same localhost.

The two containers of a hive pod share one network, so a worker can reach the agentihooks MCP server and the Serena
router of a master. While `AGENTIHOOKS_LOCAL_SECRET` is set both answer only a request that carries it, and the entries,
the command line and the probes of that home send it. While it is unset nothing is asked and nothing is sent.

    python -m scripts.local_secret

makes the settings file of a masters container: the secret, kept from the last start, and the ports of its two servers.
It ends with a named reason while a listener outside the container holds one of them; with ports as arguments it writes
nothing and asks for those. With `hold` it keeps the ports of both servers bound for as long as the container's start
script runs, so no other container can take one while a server is down.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import shlex
import socket
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from scripts import mcp_daemon, port_owner

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

    from starlette.middleware import Middleware
    from starlette.types import ASGIApp, Receive, Scope, Send

VARIABLE = "AGENTIHOOKS_LOCAL_SECRET"
HEADER = "x-local-server-secret"
ROUTER_PORT = "AGENTIHOOKS_SERENA_ROUTER_PORT"
FILE = "local-servers.env"
MASTERS_PORTS = {ROUTER_PORT: "8645", "MCP_PORT": "8644"}
_ROUTER_URL = re.compile(r"(http://(?:127\.0\.0\.1|localhost):)8643(?=/|$)")


def configured() -> str:
    return mcp_daemon.setting(VARIABLE, "")


def router_port() -> int:
    return int(mcp_daemon.setting(ROUTER_PORT, "8643"))


def refusal(*ports: int) -> str:
    """Names a listener outside this container on one of the ports, by default those of the two servers.

    Only a home that keeps a secret asks; any other gets "".
    """
    if not configured():
        return ""
    for port in ports or (mcp_daemon.configured_port(), router_port()):
        if held := port_owner.foreign(port):
            return held
    return ""


def carried(port: int) -> dict[str, str]:
    """The header a process of this home sends to its own server on the port, refused while another container holds it."""
    if held := refusal(port):
        raise port_owner.Taken(held)
    return {HEADER: secret} if (secret := configured()) else {}


def sockets(host: str, port: int) -> list[socket.socket] | None:
    """What a server of this home listens on, beside the hold of its port; None without a secret, where it binds itself."""
    if not configured():
        return None
    addresses = dict.fromkeys(str(found[4][0]) for found in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM))
    return port_owner.bound(port, addresses, socket.SO_REUSEADDR)


def hold() -> None:
    """Keep the ports of both servers bound, with or without a server, until the shell that started this ends."""
    ports = (mcp_daemon.configured_port(), router_port())
    held = [taken for port in ports for taken in port_owner.bound(port, port_owner.LOOPBACKS)]
    print("held", flush=True)
    sys.stdin.read()
    for taken in held:
        taken.close()


def reference() -> dict[str, str]:
    """The same header for a client entry, which names the variable and never holds its value."""
    return {HEADER: f"${{{VARIABLE}}}"} if configured() else {}


def to_router(spec: dict[str, Any]) -> dict[str, Any]:
    """A copy of a client entry; one that names the Serena router at its default address follows the port and the secret
    of this home."""
    url = str(spec.get("url", ""))
    if not _ROUTER_URL.search(url):
        return dict(spec)
    headers = {**cast("dict[str, str]", spec.get("headers") or {}), **reference()}
    moved = _ROUTER_URL.sub(rf"\g<1>{router_port()}", url)
    return {**spec, "url": moved, **({"headers": headers} if headers else {})}


def stamp() -> dict[str, list[str]]:
    """What a rendered home holds of these settings, for the check whether it is still current."""
    secret = configured()
    if not secret:
        return {}
    digest = hashlib.sha256(secret.encode()).hexdigest()
    return {"local_servers": [digest, str(mcp_daemon.configured_port()), str(router_port())]}


class Guard:
    """Refuses a request without the secret before any route of the server sees it."""

    def __init__(self, app: ASGIApp, secret: str) -> None:
        self._app, self._secret = app, secret.encode()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        sent = dict(cast("Iterable[tuple[bytes, bytes]]", scope.get("headers", ()))).get(HEADER.encode(), b"")
        if scope["type"] == "lifespan" or hmac.compare_digest(sent, self._secret):
            await self._app(scope, receive, send)
            return
        from starlette.responses import PlainTextResponse

        await PlainTextResponse("refused", status_code=403)(scope, receive, send)


def guards(held: str) -> list[Middleware]:
    """What a server of this home puts in front of its routes: the guard when a secret is held, nothing otherwise."""
    from starlette.middleware import Middleware

    return [Middleware(Guard, held)] if held else []


def keep(path: Path, container: Mapping[str, str]) -> dict[str, str]:
    """Write and return the settings: the secret the file already holds or a new one, and the ports the container names
    or its own."""
    lines = path.read_text().splitlines() if path.is_file() else []
    held = next((line.partition("=")[2] for line in lines if line.startswith(f"{VARIABLE}=")), "")
    settings = {VARIABLE: held or secrets.token_hex(32)}
    settings |= {name: container.get(name) or port for name, port in MASTERS_PORTS.items()}
    following = path.with_suffix(".next")
    following.touch()
    following.chmod(0o600)
    following.write_text("".join(f"{name}={shlex.quote(value)}\n" for name, value in settings.items()))
    following.replace(path)
    return settings


def main(named: list[str]) -> None:
    if named == ["hold"]:
        hold()
        return
    if not named:
        from hooks.config import environ_without_files

        kept = keep(mcp_daemon.state_dir() / FILE, environ_without_files())
        named = [kept[name] for name in MASTERS_PORTS]
    if held := refusal(*map(int, named)):
        raise port_owner.Taken(held)


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except port_owner.Taken as taken:
        sys.exit(f"worker-hive: {taken}")
