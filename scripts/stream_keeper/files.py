"""Hands out the folder of one stream of a message server, so the keeper can secure a copy from another machine.

`python -m scripts.stream_keeper.files ROOT HOST:PORT TOKEN_FILE [INTO]` serves the store under ROOT, the folder that
holds `jetstream`, which it only reads: `GET /copy?account=A&stream=S` answers with a tar of that stream's folder. A
request needs the token of TOKEN_FILE as its bearer, and a name with a path in it is refused. `fetch` is the keeper's
side.

`python -m scripts.stream_keeper.files keep ROOT INTO [ACCOUNT/STREAM...]` runs before the message server starts and
copies the folders of the named streams into a new folder under INTO, as the power cut left them; with none named,
every stream whose own settings ask for more than one copy. INTO holds at most `MOST_KEPT` such copies, and the
command ends well whatever happens, so the server always starts. A server given INTO
names those copies of a stream with `GET /kept?account=A&stream=S`, hands one out with `kept=NAME` on `/copy`, and on
`POST /settled`, the keeper's word that every stream leads, keeps only the newest.
"""

import hmac
import json
import re
import shutil
import stat
import sys
import tarfile
import time
import urllib.parse
import urllib.request
from collections.abc import Mapping, Sequence
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

NAME = re.compile(r"^[A-Za-z0-9$_=-][A-Za-z0-9$_=.-]*$")
DIRECT = urllib.request.build_opener(urllib.request.ProxyHandler({}))
FETCH_S, ASKED_S = 600.0, 30.0
MOST_FILES = 100_000
MOST_BYTES = 64 << 30
STATE_FILE = "index.db"
WHOLE = "copied.whole"
PART = ".part"
ROOM = 1.2
MOST_KEPT = 3


def folder(root: Path, account: str, stream: str) -> Path | None:
    """The folder of the stream under the store, none for a name that is no plain name or a stream that is not there."""
    if not NAME.match(account) or not NAME.match(stream) or ".." in account or ".." in stream:
        return None
    found = root / "jetstream" / account / "streams" / stream
    return found if found.is_dir() else None


def kept(into: Path | None) -> list[Path]:
    """The whole copies made before a start, the oldest first."""
    if into is None or not into.is_dir():
        return []
    return sorted(one for one in into.iterdir() if one.is_dir() and not one.name.endswith(PART))


def whole(into: Path | None, name: str) -> Path | None:
    """The whole copy of that name made before a start, none when there is none."""
    return next((one for one in kept(into) if one.name == name), None)


def copied(root: Path) -> list[tuple[str, str]]:
    """Every stream of the store whose own settings ask for more than one copy, the streams the keeper keeps; one
    whose settings can not be read counts too."""
    found: list[tuple[str, str]] = []
    for meta in sorted(root.glob("jetstream/*/streams/*/meta.inf")):
        try:
            alone = int(json.loads(meta.read_bytes())["num_replicas"]) < 2
        except (OSError, ValueError, TypeError, KeyError, OverflowError, RecursionError):
            alone = False
        if not alone:
            found.append((meta.parents[2].name, meta.parent.name))
    return found


class NoCopy(Exception):
    """Why a start made no copy; every older copy stays."""


def keep(root: Path, into: Path, names: Sequence[tuple[str, str]], stamp: str) -> Path:
    """Copy the folder of every named stream the store holds into a new folder under `into`, as it stands before its
    server starts: a waiting server deletes at its start what its snapshot names. With none named, every stream that
    `copied` finds. The copy counts once it has its name, and one that ends for any reason leaves no half. `NoCopy`
    with the reason when the store holds none of the streams, the folder holds `MOST_KEPT` copies already or has no
    room for them; the older copies stay either way, only `prune` removes them."""
    found = [
        (account, stream, held) for account, stream in names or copied(root) if (held := folder(root, account, stream))
    ]
    if not found:
        raise NoCopy("the store holds none of the streams")
    into.mkdir(parents=True, exist_ok=True)
    for half in into.glob(f"*{PART}"):
        shutil.rmtree(half)
    if len(kept(into)) >= MOST_KEPT:
        raise NoCopy(f"the folder holds {MOST_KEPT} copies already")
    if shutil.disk_usage(into).free < sum(one for _, _, held in found for _, one, _ in listing(held)) * ROOM:
        raise NoCopy("the folder has no room for the copy")
    part = into / f"{stamp}{PART}"
    try:
        for account, stream, held in found:
            shutil.copytree(held, part / "jetstream" / account / "streams" / stream, symlinks=True)
        return part.rename(into / stamp)
    except BaseException:
        shutil.rmtree(part, ignore_errors=True)
        raise


def prune(into: Path) -> None:
    """Remove the copies made before a start but the newest; the keeper calls it once every kept stream leads."""
    for old in kept(into)[:-1]:
        shutil.rmtree(old)


def handler(root: Path, token: str, into: Path | None = None) -> type[BaseHTTPRequestHandler]:
    class Copies(BaseHTTPRequestHandler):
        def asked(self) -> tuple[str, dict[str, str]] | None:
            """The path and the names of a request that carries the token; none, and a refusal sent, without it."""
            given = self.headers.get("Authorization", "")
            if not hmac.compare_digest(given.encode(), f"Bearer {token}".encode()):
                self.send_error(HTTPStatus.UNAUTHORIZED)
                return None
            found = urllib.parse.urlsplit(self.path)
            return found.path, {key: values[0] for key, values in urllib.parse.parse_qs(found.query).items()}

        def do_GET(self) -> None:
            if (asked := self.asked()) is None:
                return
            path, names = asked
            account, stream = names.get("account", ""), names.get("stream", "")
            if path == "/kept":
                body = json.dumps([one.name for one in kept(into) if folder(one, account, stream)]).encode()
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            source = whole(into, names["kept"]) if "kept" in names else root
            found = folder(source, account, stream) if path == "/copy" and source is not None else None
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

        def do_POST(self) -> None:
            if (asked := self.asked()) is None:
                return
            if asked[0] != "/settled" or into is None:
                self.send_error(HTTPStatus.NOT_FOUND)
                return
            prune(into)
            self.send_response(HTTPStatus.NO_CONTENT)
            self.end_headers()

        def log_message(self, format: str, *args: object) -> None:
            """Nothing: a copy holds logins, and its request line is no use in a log."""

    return Copies


def server(root: Path, host: str, port: int, token: str, into: Path | None = None) -> ThreadingHTTPServer:
    return ThreadingHTTPServer((host, port), handler(root, token, into))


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
    for member in held:
        if member.name == WHOLE:
            whole = True
            continue
        count, size = count + 1, size + member.size
        if count > MOST_FILES or size > MOST_BYTES:
            raise TooMuch(f"more than {MOST_FILES} files or {MOST_BYTES} bytes")
        held.extractall(target, members=[member], filter="data")  # NOSONAR
    if not whole:
        raise Cut("the copy was cut off or its files changed while they were read")


def request(url: str, token: str, path: str, names: Mapping[str, str], method: str = "GET") -> urllib.request.Request:
    return urllib.request.Request(
        f"{url}{path}?{urllib.parse.urlencode(names)}", headers={"Authorization": f"Bearer {token}"}, method=method
    )


def kept_at(url: str, token: str, account: str, stream: str) -> list[str]:
    """The names of the whole copies from before a start that a file server holds of the stream, the oldest first."""
    with DIRECT.open(request(url, token, "/kept", {"account": account, "stream": stream}), timeout=ASKED_S) as answer:
        found: list[str] = json.load(answer)
    return found


def settle(url: str, token: str) -> None:
    """Tell a file server that every kept stream leads: it keeps only its newest copy from before a start."""
    with DIRECT.open(request(url, token, "/settled", {}, "POST"), timeout=ASKED_S):
        pass


def fetch(url: str, token: str, account: str, stream: str, into: Path, kept_name: str = "") -> Path:
    """Fetch the stream's folder from a file server into `into` as a store of its own, as it stands or as the named
    copy from before a start holds it; the folder written."""
    target = into / "jetstream" / account / "streams" / stream
    target.mkdir(parents=True)
    names = {"account": account, "stream": stream} | ({"kept": kept_name} if kept_name else {})
    asked = request(url, token, "/copy", names)
    with DIRECT.open(asked, timeout=FETCH_S) as answer, tarfile.open(fileobj=answer, mode="r|") as held:  # NOSONAR
        unpack(held, target)
    return target


def step(given: Sequence[str]) -> str:
    """What the step before a server's start says for `keep ROOT INTO [ACCOUNT/STREAM...]`: the folder of its copy, or
    `no copy` and why. It raises nothing, so the message server of the same pod always starts."""
    try:
        streams = [(account, stream) for account, _, stream in (name.partition("/") for name in given[2:])]
        return str(keep(Path(given[0]), Path(given[1]), streams, time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())))
    except Exception as error:
        return f"no copy: {type(error).__name__}: {error}"


if __name__ == "__main__":
    if sys.argv[1] == "keep":
        print(step(sys.argv[2:]))
    else:
        address, _, number = sys.argv[2].rpartition(":")
        before = Path(sys.argv[4]) if len(sys.argv) > 4 else None
        server(Path(sys.argv[1]), address, int(number), Path(sys.argv[3]).read_text().strip(), before).serve_forever()
