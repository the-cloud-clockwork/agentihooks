import argparse
import fcntl
import hashlib
import html
import json
import os
import re
import shutil
import subprocess
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import cast
from urllib.parse import quote, urlsplit

from scripts.lifecycle import html_notes

PORT = 8767
ADDRESS = f"http://127.0.0.1:{PORT}"
EXTENSIONS = {
    ".html",
    ".htm",
    ".css",
    ".js",
    ".json",
    ".svg",
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".webp",
    ".ico",
    ".woff",
    ".woff2",
    ".mp4",
    ".pdf",
}
EXCLUDED = {"node_modules", "__pycache__", "tests", "mutants", "venv", "base", "source", "cache"}
PRIVATE = {"credentials.json", "auth.json", "tokens.json", "secrets.json", "server.json"}
Page = dict[str, str]


def root() -> Path:
    home = Path(os.environ.get("AGENTIHOOKS_HOME", str(Path.home() / ".agentihooks")))
    return Path(os.environ.get("AGENTIHOOKS_HTML_HOME", str(home / "html-pages"))).expanduser().resolve()


def _git(repository: Path, *args: str) -> str:
    result = subprocess.run(["git", "-C", str(repository), *args], capture_output=True, text=True, timeout=10)
    return result.stdout.strip() if result.returncode == 0 else ""


def repository_identity(repository: Path) -> tuple[str, Path]:
    common = _git(repository, "rev-parse", "--path-format=absolute", "--git-common-dir")
    if not common:
        raise ValueError("--repository must name a Git repository")
    primary = Path(common).parent.resolve()
    remote = _git(repository, "remote", "get-url", "origin")
    if not remote:
        return str(primary), primary
    parsed = urlsplit(remote if "://" in remote else "ssh://" + remote.replace(":", "/", 1))
    identity = f"{parsed.hostname or 'local'}/{parsed.path.strip('/').removesuffix('.git')}"
    return identity, primary


def repository_key(identity: str) -> str:
    name = re.sub(r"[^a-zA-Z0-9._-]+", "_", identity).strip("._")[-100:]
    return f"{name}-{hashlib.sha256(identity.encode()).hexdigest()[:12]}"


def list_pages(repository: Path | None = None, seat: str = "") -> list[Page]:
    identity = repository_identity(repository)[0] if repository is not None else ""
    records = [cast(Page, json.loads(path.read_text())) for path in (root() / "catalog").glob("*.json")]
    return sorted(
        [
            record
            for record in records
            if (not identity or record["repository"] == identity) and (not seat or record["seat"] == seat)
        ],
        key=lambda record: (record["date"], record["id"]),
        reverse=True,
    )


def seat_learnings(seat: str) -> Path:
    return html_notes.seat_learnings(root(), seat)


def _files(directory: Path) -> list[Path]:
    files: list[Path] = []
    for folder, directories, names in os.walk(directory, followlinks=False):
        directories[:] = [
            name
            for name in directories
            if not name.startswith(".")
            and name not in EXCLUDED
            and not (Path(folder) / name).resolve().is_relative_to(root())
        ]
        for name in names:
            path = Path(folder) / name
            if name.startswith(".") or name in PRIVATE or path.suffix.lower() not in EXTENSIONS:
                continue
            if path.is_symlink():
                raise ValueError(f"page assets cannot contain a symlink: {path.name}")
            files.append(path)
    return files


def _title(page: Path, given: str) -> str:
    found = re.search(r"<title\b[^>]*>(.*?)</title\s*>", page.read_text(errors="replace"), re.IGNORECASE | re.DOTALL)
    return " ".join((given or (html.unescape(found[1]) if found else page.stem)).split())


def _persist(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    pending = path.with_name(f".{path.name}.{uuid.uuid4().hex}")
    with pending.open("x") as handle:
        handle.write(content)
        handle.flush()
        os.fsync(handle.fileno())
    pending.replace(path)


def _copy(page: Path, destination: Path) -> None:
    for source in _files(page.parent):
        relative = source.relative_to(page.parent)
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        with source.open("rb") as incoming, target.open("xb") as outgoing:
            shutil.copyfileobj(incoming, outgoing)
            outgoing.flush()
            os.fsync(outgoing.fileno())


def _snapshot_stamp(directory: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted(_files(directory)):
        name = path.relative_to(directory).as_posix().encode()
        digest.update(len(name).to_bytes(8, "big"))
        digest.update(name)
        digest.update(path.stat().st_size.to_bytes(8, "big"))
        with path.open("rb") as handle:
            for block in iter(lambda: handle.read(65536), b""):
                digest.update(block)
    return digest.hexdigest()


def _save(page: Path, repository: Path, title: str, seat: str, imported: bool, update: str = "") -> Page:
    if page.is_symlink() or page.suffix.lower() not in {".html", ".htm"} or not page.is_file():
        raise ValueError("a page must be an existing HTML file, never a symlink")
    page = page.resolve()
    identity, primary = repository_identity(repository)
    stamp = _snapshot_stamp(page.parent)
    previous = [
        entry for entry in list_pages(repository) if entry["source"] == str(page) and entry["source_stamp"] == stamp
    ]
    if imported and previous:
        html_notes.record(root(), primary, previous[0])
        return previous[0]
    identifier = uuid.uuid4().hex
    relative = Path("pages") / repository_key(identity) / identifier
    destination = root() / relative
    pending = root() / f".pending-{identifier}"
    try:
        _copy(page, pending)
        destination.parent.mkdir(parents=True, exist_ok=True)
        pending.replace(destination)
    except BaseException:
        shutil.rmtree(pending, ignore_errors=True)
        raise
    record = {
        "id": identifier,
        "title": _title(page, title),
        "date": datetime.now(UTC).isoformat(timespec="seconds"),
        "repository": identity,
        "seat": seat,
        "file": str(destination / page.name),
        "url": f"{ADDRESS}/{relative.as_posix()}/{quote(page.name)}",
        "source": str(page),
        "source_stamp": stamp,
    }
    if update:
        record["update_slug"] = update
    _persist(root() / "catalog" / f"{identifier}.json", json.dumps(record, ensure_ascii=False))
    html_notes.record(root(), primary, record)
    return record


def save(
    page: Path, repository: Path, title: str = "", *, seat: str = "", imported: bool = False, update: str = ""
) -> Page:
    directory = root()
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    held_seat = seat or html_notes.current_seat()
    with (directory / ".write.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            saved = _save(page, repository, title, held_seat, imported, update)
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)
    from scripts.lifecycle.artifact_library import save_remote

    published = save_remote(saved)
    if published is not saved:
        _persist(directory / "catalog" / f"{saved['id']}.json", json.dumps(published, ensure_ascii=False))
    return published


def import_pages(directory: Path, repository: Path) -> list[Page]:
    if not directory.is_dir():
        raise ValueError("the import directory does not exist")
    return [
        save(page, repository, imported=True) for page in _files(directory) if page.suffix.lower() in {".html", ".htm"}
    ]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Retain and find permanent machine local HTML pages")
    parser.add_argument("action", choices=("list", "import"))
    parser.add_argument("--repository", type=Path)
    parser.add_argument("--directory", type=Path)
    parser.add_argument("--seat", default="")
    args = parser.parse_args(argv)
    if args.action == "import":
        if args.directory is None or args.repository is None:
            parser.error("import requires --directory and --repository")
        entries = import_pages(args.directory, args.repository)
    else:
        entries = list_pages(args.repository, args.seat)
    print(json.dumps(entries, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
