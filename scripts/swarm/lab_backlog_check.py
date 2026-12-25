"""The fresh session check that the CI lab's lease server keeps room for the connections of a full worker pod."""

import socket
from contextlib import ExitStack

UNITS = 40
TIMEOUT_S = 0.5


def room_for_a_full_pod() -> bool:
    """Whether a lease server that accepts nothing lets forty connections open, given up at the first that cannot."""
    from scripts.ci_lab import lease_api

    def unanswered(*_: object) -> lease_api.Reply:
        return 404, {}

    with ExitStack() as opened:
        server = opened.enter_context(lease_api.bind("127.0.0.1", 0, unanswered))
        try:
            for _ in range(UNITS):
                opened.enter_context(socket.create_connection(("127.0.0.1", server.server_port), TIMEOUT_S))
        except TimeoutError:
            return False
    return True
