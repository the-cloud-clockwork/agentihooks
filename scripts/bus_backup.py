"""Copy the message server's streams to an object store and prove each copy by restoring it.

The last line is OK with the counts or FAILED with the reason. Nothing printed holds content, a key or a login."""

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Generator, Mapping
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from nats.js.errors import APIError

from hooks.memory import archive
from scripts.events.config import URL_ENV, credentials_from, signed_in
from scripts.swarm_v2 import backup, backup_jetstream
from scripts.swarm_v2.artifacts.object_store import ObjectStoreBackend

STREAMS = "AGENTIHOOKS_BACKUP_STREAMS"
INBOX = "AGENTIHOOKS_BACKUP_INBOX"
BUCKET = "SWARM_BACKUP_BUCKET"
ENDPOINT = "MINIO_ENDPOINT"
KEY_ID = "MINIO_ACCESS_KEY_ID"
KEY = "MINIO_SECRET_ACCESS_KEY"
FOLDER = "message-server/"
PROVEN = "/proven.json"
LOGINS = frozenset({"KV_swarm-records", "KV_swarm-login-records", "KV_hive-credentials"})
PROGRAM = "nats-server"
START_S = 30.0
STOP_S = 30.0
ROOM = 1 << 40
PAYLOAD = 64 << 20


class Failed(Exception):
    pass


def _tell(step: str) -> None:
    print(step, file=sys.stderr, flush=True)


def _setting(environ: Mapping[str, str], name: str) -> str:
    value = environ.get(name)
    if not value:
        raise Failed(f"{name} is not set")
    return value


def _program() -> str:
    found = shutil.which(PROGRAM)
    if found is None:
        raise Failed(f"there is no {PROGRAM} program to restore a copy with")
    return found


def _streams(environ: Mapping[str, str]) -> list[str]:
    names = _setting(environ, STREAMS).split()
    for name in names:
        if name in LOGINS:
            raise Failed(f"{name} holds logins and stays out of the object store")
    return names


def _objects(environ: Mapping[str, str]) -> ObjectStoreBackend:
    import boto3  # pyright: ignore[reportMissingTypeStubs]
    from botocore.config import Config  # pyright: ignore[reportMissingTypeStubs]

    client: Any = boto3.client(  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
        "s3",
        endpoint_url=_setting(environ, ENDPOINT),
        region_name="us-east-1",
        config=Config(signature_version="s3v4", s3={"addressing_style": "path"}),
        aws_access_key_id=_setting(environ, KEY_ID),
        aws_secret_access_key=_setting(environ, KEY),
    )
    return ObjectStoreBackend(client, _setting(environ, BUCKET), FOLDER)


class _Copy:
    """The parts of one copy, in a folder of their own, so no part ends with an older copy."""

    def __init__(self, objects: ObjectStoreBackend, name: str) -> None:
        self.objects = objects
        self.name = name

    def put(self, data: bytes) -> str:
        digest = hashlib.sha256(data).hexdigest()
        self.objects.write(f"{self.name}/{digest}", data)
        return digest

    def get(self, digest: str) -> bytes:
        key = f"{self.name}/{digest}"
        size = self.objects.size(key)
        if size is None:
            raise archive.EvidenceIntegrityError(archive.MISSING)
        data = self.objects.read(key, 0, size)
        if hashlib.sha256(data).hexdigest() != digest:
            raise archive.EvidenceIntegrityError(archive.ALTERED)
        return data


def _url(ports: Path, process: subprocess.Popen[bytes]) -> str:
    stop = time.monotonic() + START_S
    while process.poll() is None and time.monotonic() < stop:
        try:
            return json.loads(ports.read_text())["nats"][0]
        except (FileNotFoundError, json.JSONDecodeError):
            time.sleep(0.05)
    raise Failed("the throwaway server did not start")


@contextmanager
def _throwaway() -> Generator[str]:
    program = _program()
    with tempfile.TemporaryDirectory(prefix="bus-backup-", ignore_cleanup_errors=True) as held:
        folder = Path(held)
        config = folder / "server.conf"
        limits = {"store_dir": str(folder / "store"), "max_file_store": ROOM}
        config.write_text(json.dumps({"jetstream": limits, "max_payload": PAYLOAD, "ports_file_dir": held}))
        command = [program, "-c", str(config), "-a", "127.0.0.1", "-p", "-1"]
        process = subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            yield _url(folder / f"{Path(program).name}_{process.pid}.ports", process)
        finally:
            process.terminate()
            try:
                process.wait(STOP_S)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


def _restored(copy: _Copy, set_id: str) -> str:
    """Restore a copy into a throwaway server, print what each stream holds and return the line that says so."""
    with _throwaway() as url:
        server = backup_jetstream.Server(url, replicas=1, copied=frozenset())
        report = backup_jetstream.drill(copy, set_id, server, False, _tell)
    if "error" in report:
        raise Failed(f"the copy does not restore: {report['error']}")
    if report["status"] != backup.VERIFIED:
        lost = "; ".join(f"{name} in {' and '.join(facts)}" for name, facts in report["lost"].items())
        raise Failed(f"the restored copy differs: {lost}")
    streams = json.loads(copy.get(set_id))["streams"]
    for name, entry in streams.items():
        print(f"{name}: {entry['messages']} messages")
    messages = sum(entry["messages"] for entry in streams.values())
    return f"OK {copy.name} restored, {len(streams)} streams, {messages} messages"


def run(environ: Mapping[str, str]) -> str:
    """Take a copy and restore it from the store; only a copy that restored is marked as proven."""
    _program()
    names = _streams(environ)
    named, objects = _setting(environ, URL_ENV), _objects(environ)
    url, credentials = signed_in(named, credentials_from(environ))
    server = backup_jetstream.Server(url or named, credentials, inbox=environ.get(INBOX))
    now = time.time()
    copy = _Copy(objects, f"{datetime.fromtimestamp(now, UTC):%Y-%m-%dT%H%M%SZ}")
    set_id = backup_jetstream.capture(server, copy, now, names, _tell)
    line = _restored(copy, set_id)
    objects.write(copy.name + PROVEN, json.dumps({"set": set_id}).encode())
    return line


def check(environ: Mapping[str, str], name: str | None) -> str:
    """Restore a kept copy again, by default the newest proven one."""
    objects = _objects(environ)
    proven = [key.removesuffix(PROVEN) for key in objects.keys("") if key.endswith(PROVEN)]
    found = [held for held in proven if name in (None, held)]
    if not found:
        raise Failed("the store holds no proven copy" + (f" {name}" if name else ""))
    copy, mark = _Copy(objects, max(found)), max(found) + PROVEN
    return _restored(copy, json.loads(objects.read(mark, 0, objects.size(mark) or 0))["set"])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agentihooks bus-backup", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("run", help="Copy the named streams, restore the copy and compare")
    kept = commands.add_parser("check", help="Restore a kept copy again")
    kept.add_argument("name", nargs="?", help="Name of the copy; the newest proven one by default")
    args = parser.parse_args(argv)
    try:
        print(run(os.environ) if args.command == "run" else check(os.environ, args.name))
    except (Failed, backup.Refused, archive.EvidenceIntegrityError, APIError) as error:
        print(f"FAILED: {error}")
        return 1
    except Exception as error:
        print(f"FAILED: {type(error).__name__}")
        return 1
    return 0
