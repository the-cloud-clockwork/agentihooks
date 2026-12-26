"""Live check that the installed downloader reads a locked tool from the registry copy before its public address."""

import hashlib
import io
import urllib.error
import urllib.request
from contextlib import redirect_stdout
from unittest.mock import patch

from scripts.swarm_v2 import worker_image

BODY = b"tool"
PUBLIC = "https://example.test/1.2.3/tool"


def _hosts(copied: bool) -> list[str]:
    """The hosts that served the tool's bytes, with a registry that holds the copy or lacks it."""

    def opened(source: str | urllib.request.Request, timeout: int) -> io.BytesIO:
        if isinstance(source, urllib.request.Request):
            if not copied:
                raise urllib.error.URLError("no copy")
            return io.BytesIO(BODY)
        return io.BytesIO(BODY if source == PUBLIC else b'{"token": "anonymous"}')

    digest = hashlib.sha256(BODY).hexdigest()
    printed = io.StringIO()
    with patch.object(urllib.request, "urlopen", opened), redirect_stdout(printed):
        worker_image.fetch("tool", {"url": PUBLIC, "sha256": digest, "copy": "ghcr.io/example/tools"}, None)
    return [line.split(" from ")[1].split()[0] for line in printed.getvalue().splitlines() if " bytes from " in line]


def read_first() -> bool:
    """Whether the copy serves the tool when the registry holds it, and the public address when it does not."""
    return _hosts(True) == ["ghcr.io"] and _hosts(False) == ["example.test"]


class _Part(io.BytesIO):
    """A range answer with some bytes of the file still to come."""

    status = 206

    def __init__(self, body: bytes, left: int) -> None:
        super().__init__(body)
        self.length = left


def cut_goes_on() -> bool:
    """Whether a copy whose line closed early is asked again for the bytes after the ones held."""
    asked: list[tuple[str, str | None]] = []

    def opened(source: str | urllib.request.Request, timeout: int) -> io.BytesIO:
        if isinstance(source, str):
            return io.BytesIO(BODY if source == PUBLIC else b'{"token": "anonymous"}')
        wanted = source.get_header("Range")
        asked.append((source.host, wanted))
        return _Part(BODY[2:], 0) if wanted else _Part(BODY[:2], 2)

    digest = hashlib.sha256(BODY).hexdigest()
    with patch.object(urllib.request, "urlopen", opened), redirect_stdout(io.StringIO()):
        held = worker_image.fetch("tool", {"url": PUBLIC, "sha256": digest, "copy": "ghcr.io/example/tools"}, None)
    return held == BODY and asked == [("ghcr.io", None), ("ghcr.io", "bytes=2-")]
