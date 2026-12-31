import os
import socket
import subprocess
import sys
from contextlib import ExitStack

from hooks.mcp import _peer
from scripts import owned_exec


def read() -> bool:
    script = (
        "import socket, sys\n"
        "host, server, source = sys.argv[1:]\n"
        "with socket.socket(socket.AF_INET6 if ':' in host else socket.AF_INET) as client:\n"
        "    client.bind((host, int(source)))\n"
        "    client.connect((host, int(server)))\n"
        "    print(client.getsockname()[1], flush=True)\n"
        "    client.recv(1)\n"
    )
    try:
        with ExitStack() as stack:
            listener = stack.enter_context(socket.socket(socket.AF_INET6))
            listener.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
            listener.bind(("::", 0))
            listener.listen(2)
            listener.settimeout(5)
            server, port = listener.getsockname()[1], 0
            callers: list[tuple[subprocess.Popen[str], socket.socket]] = []
            for host in ("127.0.0.1", "::1"):
                command, env = owned_exec.command(
                    [sys.executable, "-c", script, host, str(server), str(port)],
                    kind="bounded-child",
                    env={"PATH": os.defpath},
                    stdio=False,
                )
                process = stack.enter_context(
                    subprocess.Popen(
                        command,
                        env=env,
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.DEVNULL,
                        text=True,
                    )
                )
                stack.callback(process.kill)
                connection, _ = listener.accept()
                stack.enter_context(connection)
                if process.stdout is None:
                    return False
                source = int(process.stdout.readline())
                if port and source != port:
                    return False
                port = source
                callers.append((process, connection))
            return all(
                process.poll() is None
                and _peer.holder(connection.getpeername()[:2], connection.getsockname()[:2]) == process.pid
                for process, connection in callers
            )
    except (OSError, ValueError):
        return False
