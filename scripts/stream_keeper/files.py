"""Hands out the folder of one stream of a message server, so the keeper can secure a copy from another machine.

`python -m scripts.stream_keeper.files ROOT HOST:PORT TOKEN_FILE` serves the store under ROOT, the folder that holds
`jetstream`, which it only reads: `GET /copy?account=A&stream=S` answers with a tar of that stream's folder. A request
needs the token of TOKEN_FILE as its bearer, and a name with a path in it is refused. `fetch` is the keeper's side.

`python -m scripts.stream_keeper.files keep ROOT INTO ACCOUNT/STREAM...` runs before the message server starts and
copies the folders of the named streams into a new folder under INTO, as the power cut left them.
"""

import hmac
import re
import shutil
import stat
import sys
import tarfile
import time
import urllib.parse
import urllib.request
from collections.abc import Sequence
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

NAME = re.compile(r"^[A-Za-z0-9$_=-][A-Za-z0-9$_=.-]*$")
DIRECT = urllib.request.build_opener(urllib.request.ProxyHandler({}))
FETCH_S = 600.0
MOST_FILES = 100_000
MOST_BYTES = 64 << 30
STATE_FILE = "index.db"
WHOLE = "copied.whole"
PART = ".part"
ROOM = 1.2


def folder(root: Path, account: str, stream: str) -> Path | None:
    """The folder of the stream under the store, none for a name that is no plain name or a stream that is not there."""
    if not NAME.match(account) or not NAME.match(stream) or ".." in account or ".." in stream:
        return None
    found = root / "jetstream" / account / "streams" / stream
    return found if found.is_dir() else None


def kept(into: Path) -> list[Path]:
    """The whole copies made before a start, the oldest first."""
    if not into.is_dir():
        return []
    return sorted(one for one in into.iterdir() if one.is_dir() and not one.name.endswith(PART))


def keep(root: Path, into: Path, names: Sequence[tuple[str, str]], stamp: str) -> Path | None:
    """Copy the folder of every named stream the store holds into a new folder under `into`, as it stands before its
    server starts: a waiting server deletes at its start what its snapshot names. The copy counts once it has its
    name. None, and no copy, when the store holds none of the streams or the folder has no room for them; the older
    copies stay either way, only `prune` removes them."""
    found = [(account, stream, held) for account, stream in names if (held := folder(root, account, stream))]
    if not found:
        return None
    into.mkdir(parents=True, exist_ok=True)
    for half in into.glob(f"*{PART}"):
        shutil.rmtree(half)
    size = sum(one for _, _, held in found for _, one, _ in listing(held))
    if shutil.disk_usage(into).free < size * ROOM:
        return None
    part = into / f"{stamp}{PART}"
    for account, stream, held in found:
        shutil.copytree(held, part / "jetstream" / account / "streams" / stream)
    return part.rename(into / stamp)


def prune(into: Path) -> None:
    """Remove the copies made before a start but the newest; the keeper calls it once every kept stream leads."""
    for old in kept(into)[:-1]:
        shutil.rmtree(old)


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
            before = listing(found)
            with tarfile.open(fileobj=self.wfile, mode="w|") as out:  # NOSONAR
                out.add(found, arcname=".", filter=lambda member: member if member.isfile() or member.isdir() else None)
                if listing(found) == before:
                    out.addfile(tarfile.TarInfo(WHOLE))

        def log_message(self, format: str, *args: object) -> None:
            """Nothing: a copy holds logins, and its request line is no use in a log."""

    return Copies


def server(root: Path, host: str, port: int, token: str) -> ThreadingHTTPServer:
    return ThreadingHTTPServer((host, port), handler(root, token))


class TooMuch(tarfile.TarError):
    """An answer holds more files or bytes than the folder of a stream may."""


class Cut(tarfile.TarError):
    """An answer ended without the mark of a whole copy."""


def listing(folder: Path) -> list[tuple[str, int, int]]:
    """Every file of the folder with its size and the time of its last write, without the state file a copy leaves
    out: two equal listings say that nothing was written in between."""
    found = list[tuple[str, int, int]]()
    for path in sorted(folder.rglob("*")):
        try:
            held = path.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISREG(held.st_mode) and path.name != STATE_FILE:
            found.append((str(path.relative_to(folder)), held.st_size, held.st_mtime_ns))
    return found


def unpack(held: tarfile.TarFile, target: Path) -> None:
    """Write the files of the tar below `target`, and stop before the one that passes `MOST_FILES` or `MOST_BYTES`.
    The tar has to end with the mark of a whole copy, which the server leaves out when a file changed meanwhile."""
    count = size = 0
    whole = False
    held.extraction_filter = tarfile.data_filter
    for member in held:
        if member.name == WHOLE:
            whole = True
            continue
        count, size = count + 1, size + member.size
        if count > MOST_FILES or size > MOST_BYTES:
            raise TooMuch(f"more than {MOST_FILES} files or {MOST_BYTES} bytes")
        held.extract(member, target)
    if not whole:
        raise Cut("the copy was cut off or its files changed while they were read")


def fetch(url: str, token: str, account: str, stream: str, into: Path) -> Path:
    """Fetch the stream's folder from a file server into `into` as a store of its own; the folder written."""
    target = into / "jetstream" / account / "streams" / stream
    target.mkdir(parents=True)
    names = urllib.parse.urlencode({"account": account, "stream": stream})
    asked = urllib.request.Request(f"{url}/copy?{names}", headers={"Authorization": f"Bearer {token}"})
    with DIRECT.open(asked, timeout=FETCH_S) as answer, tarfile.open(fileobj=answer, mode="r|") as held:  # NOSONAR
        unpack(held, target)
    return target


if __name__ == "__main__":
    if sys.argv[1] == "keep":
        streams = [(account, stream) for account, _, stream in (name.partition("/") for name in sys.argv[4:])]
        print(keep(Path(sys.argv[2]), Path(sys.argv[3]), streams, time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())))
    else:
        address, _, number = sys.argv[2].rpartition(":")
        server(Path(sys.argv[1]), address, int(number), Path(sys.argv[3]).read_text().strip()).serve_forever()
