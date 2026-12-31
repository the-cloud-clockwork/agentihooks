import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import partial
from importlib import import_module
from pathlib import Path
from typing import Any

from hooks.memory.archive import ObjectStore
from scripts import owned_launches
from scripts.events.bus import StateStore
from scripts.events.config import credentials_from
from scripts.scheduler.core import OPEN, Scheduler
from scripts.scheduler.lease import Busy, dispatch_lock, verify_lease

PREFIX = "AGENTIHOOKS_BACKUP_"
ENV = frozenset(
    PREFIX + name
    for name in (
        "SCHEDULE",
        "ENDPOINT",
        "BUCKET",
        "PREFIX",
        "RETENTION_SECONDS",
        "SCRATCH",
        "SCRATCH_BYTES",
        "ACCESS_KEY",
        "SECRET_KEY",
        "CREDENTIALS",
    )
)
OWNER = "jetstream-backup"


@dataclass(frozen=True)
class Settings:
    schedule: str
    endpoint: str
    bucket: str
    prefix: str
    retention_seconds: int
    scratch: Path
    scratch_bytes: int
    url: str
    credentials: str | None
    access_key: str = field(repr=False)
    secret_key: str = field(repr=False)

    @classmethod
    def load(cls) -> "Settings | None":
        if not os.environ.get(PREFIX + "SCHEDULE"):
            return None
        config = cls(
            schedule=os.environ[PREFIX + "SCHEDULE"],
            endpoint=os.environ[PREFIX + "ENDPOINT"],
            bucket=os.environ[PREFIX + "BUCKET"],
            prefix=os.environ[PREFIX + "PREFIX"].strip("/"),
            retention_seconds=int(os.environ[PREFIX + "RETENTION_SECONDS"]),
            scratch=Path(os.environ[PREFIX + "SCRATCH"]),
            scratch_bytes=int(os.environ[PREFIX + "SCRATCH_BYTES"]),
            url=os.environ["AGENTIHOOKS_BUS_URL"],
            credentials=os.environ.get(PREFIX + "CREDENTIALS") or os.environ.get("AGENTIHOOKS_BUS_CREDENTIALS"),
            access_key=os.environ[PREFIX + "ACCESS_KEY"],
            secret_key=os.environ[PREFIX + "SECRET_KEY"],
        )
        if not all((config.endpoint, config.bucket, config.url, config.access_key, config.secret_key)):
            raise ValueError("backup requires endpoint, bucket, bus and credentials")
        if not re.fullmatch(r"[A-Za-z0-9_-]+(?:/[A-Za-z0-9_-]+)*", config.prefix):
            raise ValueError("backup prefix must name a dedicated object prefix")
        if config.retention_seconds <= 0 or config.scratch_bytes <= 0:
            raise ValueError("backup retention and scratch size must be positive")
        return config

    def scope(self) -> str:
        return hashlib.sha256(json.dumps([self.endpoint, self.bucket, self.prefix, self.url]).encode()).hexdigest()


def ensure(scheduler: Scheduler, *, now: float | None = None) -> str | None:
    config = Settings.load()
    previous = json.loads(scheduler.read(OWNER) or "{}")
    signature = "" if config is None else json.dumps([config.scope(), config.schedule])
    entry_id = previous.get("entry")
    if entry_id:
        entry = scheduler.get(entry_id)
        if config is not None and previous.get("signature") == signature and entry.state in OPEN:
            return str(entry_id)
        entry.cancel()
    if config is None:
        if previous:
            scheduler.put(OWNER, "{}")
        return None
    entry = scheduler.cron(
        owner=OWNER, payload=config.scope(), expression=config.schedule, slot=fire, replace=True, now=now
    )
    scheduler.put(OWNER, json.dumps({"entry": entry.id, "signature": signature}))
    return entry.id


def fire(event: dict[str, Any], delivery_id: str, state: StateStore) -> None:
    owned_launches.job(
        lambda: subprocess.Popen(
            [sys.executable, "-m", "scripts.drills.scheduled_backup", str(event["scheduled_at"])],
            stdin=subprocess.DEVNULL,
            start_new_session=True,
        )
    )


def _delete(client: Any, bucket: str, keys: list[str]) -> None:
    if not keys:
        return
    response = client.delete_objects(Bucket=bucket, Delete={"Objects": [{"Key": key} for key in keys]})
    if response.get("Errors"):
        raise RuntimeError("backup retention could not delete every expired object")


def prune(client: Any, config: Settings, scheduled_at: float, check: Callable[[], None]) -> None:
    root = config.prefix + "/"
    paginator = client.get_paginator("list_objects_v2")
    expired: set[str] = set()
    for page in paginator.paginate(Bucket=config.bucket, Prefix=root):
        for item in page.get("Contents", []):
            key = str(item["Key"])
            if not key.startswith(root):
                continue
            name, _, suffix = key[len(root) :].partition("/")
            if name.isdecimal() and suffix and int(name) < scheduled_at - config.retention_seconds:
                expired.add(root + name + "/")
    for prefix in sorted(expired):
        check()
        _delete(client, config.bucket, [prefix + "manifest.json"])
        pending: list[str] = []
        for page in paginator.paginate(Bucket=config.bucket, Prefix=prefix):
            for item in page.get("Contents", []):
                key = str(item["Key"])
                if key.startswith(prefix):
                    pending.append(key)
                if len(pending) == 1000:
                    check()
                    _delete(client, config.bucket, pending)
                    pending = []
        check()
        _delete(client, config.bucket, pending)


def capture(server: Any, store: ObjectStore, now: float) -> str:
    from scripts.swarm_v2 import backup_jetstream

    return backup_jetstream.capture(server, store, now)


def run(config: Settings, state: StateStore, scheduled_at: float, client: Any) -> bool:
    from scripts.swarm_v2.backup_jetstream import Server

    shared = Scheduler(state, machine=OWNER + "-" + config.scope(), namespace="")
    try:
        with dispatch_lock(state, shared.name("capture-lock")) as lease:
            completed = float(shared.read("completed") or "-1")
            if scheduled_at <= completed:
                return False
            config.scratch.mkdir(parents=True, exist_ok=True)
            if shutil.disk_usage(config.scratch).free < config.scratch_bytes:
                raise ValueError("backup scratch cannot hold the configured whole store")
            prefix = f"{config.prefix}/{int(scheduled_at)}/"
            with tempfile.TemporaryDirectory(prefix="capture-", dir=config.scratch) as directory:
                root = Path(directory)
                credentials = credentials_from({**os.environ, "AGENTIHOOKS_BUS_CREDENTIALS": config.credentials or ""})
                manifest = capture(Server(config.url, credentials), ObjectStore(root), scheduled_at)
                for path in sorted(root.rglob("*")):
                    if path.is_file():
                        verify_lease(state, lease)
                        client.upload_file(
                            str(path), config.bucket, prefix + "objects/" + path.relative_to(root).as_posix()
                        )
                verify_lease(state, lease)
                client.put_object(
                    Bucket=config.bucket,
                    Key=prefix + "manifest.json",
                    Body=json.dumps({"manifest": manifest, "scheduled_at": scheduled_at}).encode(),
                    ContentType="application/json",
                )
            verify_lease(state, lease)
            shared.put("completed", str(scheduled_at))
            prune(client, config, scheduled_at, partial(verify_lease, state, lease))
            return True
    except Busy:
        return False


def main() -> None:
    config = Settings.load()
    if config is None:
        return
    sdk: Any = import_module("boto3")
    client = sdk.client(
        "s3", endpoint_url=config.endpoint, aws_access_key_id=config.access_key, aws_secret_access_key=config.secret_key
    )
    run(config, Scheduler().state, float(sys.argv[1]), client)


if __name__ == "__main__":
    main()
