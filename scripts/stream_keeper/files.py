"""Hands out the folder of one stream of a message server, so the keeper can secure a copy from another machine.

`python -m scripts.stream_keeper.files ROOT HOST:PORT TOKEN_FILE` serves the store under ROOT, the folder that holds
`jetstream`, which it only reads: `GET /copy?account=A&stream=S` answers with a tar of that stream's folder. A request
needs the token of TOKEN_FILE as its bearer, and a name with a path in it is refused. `fetch` is the keeper's side.
"""

import hmac
import re
import sys
import tarfile
import urllib.parse
import urllib.request
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

NAME = re.compile(r"^[A-Za-z0-9$_=-][A-Za-z0-9$_=.-]*$")
DIRECT = urllib.request.build_opener(urllib.request.ProxyHandler({}))
FETCH_S = 600.0
MOST_FILES = 100_000
MOST_BYTES = 64 << 30


def folder(root: Path, account: str, stream: str) -> Path | None:
    """The folder of the stream under the store, none for a name that is no plain name or a stream that is not there."""
    if not NAME.match(account) or not NAME.match(stream) or ".." in account or ".." in stream:
        return None
    found = root / "jetstream" / account / "streams" / stream
    return found if found.is_dir() else None


def handler(root: Path, token: str) -> type[BaseHTTPRequestHandler]:
    class Copies(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            asked = urllib.parse.urlsplit(self.path)
            names = urllib.parse.parse_qs(asked.query)
            given = self.headers.get("Authorization", "")
            if not hmac.compare_digest(given.encode(), f"Bearer {token}".encode()):
                self.send_error(HTTPStatus.UNAUTHORIZED)
                return
            found = (
                folder(root, *(names.get(key, [""])[0] for key in ("account", "stream")))
                if asked.path == "/copy"
                else None
            )
            if found is None:
                self.send_error(HTTPStatus.NOT_FOUND)
                return
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "application/x-tar")
            self.end_headers()
            with tarfile.open(fileobj=self.wfile, mode="w|") as out:  # NOSONAR: writes an archive, expands nothing
                out.add(found, arcname=".", filter=lambda member: member if member.isfile() or member.isdir() else None)

        def log_message(self, format: str, *args: object) -> None:
            """Nothing: a copy holds logins, and its request line is no use in a log."""

    return Copies


def server(root: Path, host: str, port: int, token: str) -> ThreadingHTTPServer:
    return ThreadingHTTPServer((host, port), handler(root, token))


class TooMuch(tarfile.TarError):
    """An answer holds more files or bytes than the folder of a stream may."""


def unpack(held: tarfile.TarFile, target: Path) -> None:
    """Write the files of the tar below `target`, and stop before the one that passes `MOST_FILES` or `MOST_BYTES`."""
    count = size = 0
    for member in held:
        count, size = count + 1, size + member.size
        if count > MOST_FILES or size > MOST_BYTES:
            raise TooMuch(f"more than {MOST_FILES} files or {MOST_BYTES} bytes")
        held.extract(member, target, filter="data")


def fetch(url: str, token: str, account: str, stream: str, into: Path) -> Path:
    """Fetch the stream's folder from a file server into `into` as a store of its own; the folder written."""
    target = into / "jetstream" / account / "streams" / stream
    target.mkdir(parents=True)
    names = urllib.parse.urlencode({"account": account, "stream": stream})
    asked = urllib.request.Request(f"{url}/copy?{names}", headers={"Authorization": f"Bearer {token}"})
    with (
        DIRECT.open(asked, timeout=FETCH_S) as answer,
        tarfile.open(fileobj=answer, mode="r|") as held,  # NOSONAR: uncompressed, count and size bounded
    ):
        unpack(held, target)
    return target


if __name__ == "__main__":
    address, _, number = sys.argv[2].rpartition(":")
    server(Path(sys.argv[1]), address, int(number), Path(sys.argv[3]).read_text().strip()).serve_forever()
