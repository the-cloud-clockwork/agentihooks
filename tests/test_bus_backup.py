"""The backup of the message server: a copy in the object store, proven by a restore, with a login that only reads."""

import asyncio
import io
import json
import os
import secrets
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import nats
import pytest
from botocore.exceptions import ClientError, EndpointConnectionError
from nats.errors import TimeoutError as NatsTimeout
from nats.js import JetStreamContext, api
from nats.js.errors import NotFoundError

from hooks.memory import archive
from scripts import bus_backup
from scripts.cli_delegates import delegated_cli
from scripts.events import nats_batch
from tests.events import nats_server

pytestmark = pytest.mark.unit

NAMES = ("AGENTIHOOKS-INBOX", "KV_names")
PAYLOAD = secrets.token_hex(16)
LOGIN = secrets.token_hex(16)
STORE_LOGIN = secrets.token_hex(16)
COUNTS = ["AGENTIHOOKS-INBOX: 1 messages", "KV_names: 2 messages"]


class Bucket:
    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}
        self.down = False

    def _reached(self) -> None:
        if self.down:
            raise EndpointConnectionError(endpoint_url="http://store.invalid")

    def _held(self, key: str) -> bytes:
        self._reached()
        if key not in self.objects:
            raise ClientError({"Error": {"Code": "NoSuchKey"}}, "GetObject")
        return self.objects[key]

    def put_object(self, *, Bucket: str, Key: str, Body: bytes) -> None:
        self._reached()
        self.objects[Key] = Body

    def head_object(self, *, Bucket: str, Key: str) -> dict[str, int]:
        return {"ContentLength": len(self._held(Key))}

    def get_object(self, *, Bucket: str, Key: str, Range: str) -> dict[str, io.BytesIO]:
        start, _, end = Range.removeprefix("bytes=").partition("-")
        return {"Body": io.BytesIO(self._held(Key)[int(start) : int(end) + 1])}

    def list_objects_v2(self, *, Bucket: str, Prefix: str) -> dict[str, list[dict[str, str]]]:
        self._reached()
        return {"Contents": [{"Key": key} for key in self.objects if key.startswith(Prefix)]}


async def _seed(url: str) -> None:
    client = await nats.connect(url)
    js = client.jetstream()
    kv = await js.create_key_value(bucket="names", history=1)
    for key in ("one", "two", "one"):
        await kv.put(key, PAYLOAD.encode())
    await js.add_stream(name="AGENTIHOOKS-INBOX", subjects=["inbox.>"])
    await js.publish("inbox.first", PAYLOAD.encode())
    await js.create_key_value(bucket="not-asked-for")
    await client.close()


@pytest.fixture
def source(tmp_path: Path) -> Iterator[str]:
    """A server whose backup user may only read the two named streams; yields its address and port."""
    calls = ("$JS.API.STREAM.INFO.{}", "$JS.API.STREAM.MSG.GET.{}", "$JS.API.CONSUMER.CREATE.{}")
    calls = (*calls, "$JS.API.CONSUMER.DELETE.{}.*", "$JS.FC.{}.>")
    allowed = [call.format(name) for call in calls for name in NAMES]
    permissions = {"publish": {"allow": allowed}, "subscribe": {"allow": ["_INBOX_BACKUP.>"]}}
    single = {**permissions, "publish": {"allow": [subject for subject in allowed if ".STREAM." in subject]}}
    users = [
        {"user": "admin", "password": LOGIN},
        {"user": "backup", "password": LOGIN, "permissions": permissions},
        {"user": "single", "password": LOGIN, "permissions": single},
    ]
    with nats_server.storage(tmp_path / "source") as store:
        settings = {
            "jetstream": {"store_dir": str(store), "max_file_store": nats_server.STORE_LIMIT},
            "authorization": {"users": users},
        }
        config = tmp_path / "source.conf"
        config.write_text(json.dumps(settings))

        def command(port: int) -> list[str]:
            return [nats_server.binary(), "-c", str(config), "-a", "127.0.0.1", "-p", str(port)]

        with nats_server.on_free_port(command, tmp_path / "source.log") as port:
            asyncio.run(_seed(f"nats://admin:{LOGIN}@127.0.0.1:{port}"))
            yield f"127.0.0.1:{port}"


@pytest.fixture(params=("memory", "disk"))
def storage_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest) -> Path:
    memory = tmp_path / "memory"
    memory.mkdir()
    monkeypatch.setattr(nats_server, "MEMORY", memory)
    monkeypatch.setattr(nats_server, "MEMORY_ROOM", 0 if request.param == "memory" else 1 << 60)
    return memory if request.param == "memory" else tmp_path


@pytest.mark.feature("ci-nats-test-stores")
@pytest.mark.usefixtures("storage_root")
def test_backup_source_uses_available_memory_and_keeps_the_disk_fallback(
    storage_root: Path, source: str, tmp_path: Path
) -> None:
    assert source.startswith("127.0.0.1:")
    settings = json.loads((tmp_path / "source.conf").read_text())["jetstream"]
    assert Path(settings["store_dir"]).is_relative_to(storage_root)
    if storage_root == tmp_path:
        assert Path(settings["store_dir"]) == tmp_path / "source"
    assert settings["max_file_store"] == nats_server.STORE_LIMIT


@pytest.mark.skipif(
    "PROOF_REPORT_DIR" not in os.environ, reason="Paired timing evidence runs only in focused CI proofs"
)
def test_twelve_thousand_record_writes_on_disk_and_memory(tmp_path: Path, memory_path: Path) -> None:
    from time import perf_counter

    from scripts.events.config import BusConfig
    from scripts.events.factory import open_bus
    from scripts.inbox.record_store import Answering
    from scripts.inbox.records import Write, key_of

    rows: list[dict[str, Any]] = []
    names = [key_of("row", str(number)) for number in range(12_000)]
    try:
        for repeat in range(3):
            for backend, root in (("disk", tmp_path), ("memory", memory_path)):
                with nats_server.running(root / f"records-{repeat}", on_disk=True) as url:
                    bus = open_bus(BusConfig(backend="nats", url=url))
                    try:
                        records = Answering(bus, "ci-storage-timing")
                        records.provision()
                        started = perf_counter()
                        records.load(dict.fromkeys(names, Write(b"." * 1000)))
                        rows.append({"round": repeat + 1, "backend": backend, "seconds": perf_counter() - started})
                    finally:
                        bus.close()
    finally:
        report = Path(os.environ["PROOF_REPORT_DIR"]) / "nats-store-timing.json"
        report.parent.mkdir(parents=True, exist_ok=True)
        report.write_text(json.dumps({"records": 12_000, "bytes_each": 1000, "measurements": rows}, indent=2))
    assert len(rows) == 6


@pytest.fixture
def bucket(monkeypatch: pytest.MonkeyPatch) -> Bucket:
    held = Bucket()
    monkeypatch.setattr("boto3.client", lambda *_, **__: held)
    settings = {
        "AGENTIHOOKS_BUS_URL": "nats://127.0.0.1:1",
        "AGENTIHOOKS_BACKUP_STREAMS": " ".join(NAMES),
        "AGENTIHOOKS_BACKUP_INBOX": "_INBOX_BACKUP",
        "SWARM_BACKUP_BUCKET": "drill",
        "MINIO_ENDPOINT": "http://store.invalid",
        "MINIO_ACCESS_KEY_ID": "drill",
        "MINIO_SECRET_ACCESS_KEY": STORE_LOGIN,
    }
    for name, value in settings.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("AGENTIHOOKS_BUS_CREDENTIALS", raising=False)
    return held


@pytest.fixture
def live(source: str, bucket: Bucket, monkeypatch: pytest.MonkeyPatch) -> Bucket:
    monkeypatch.setenv("AGENTIHOOKS_BUS_URL", f"nats://backup:{LOGIN}@{source}")
    return bucket


def _ended(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, list[str]]:
    code = bus_backup.main(list(argv))
    shown = capsys.readouterr()
    for hidden in (PAYLOAD, LOGIN, STORE_LOGIN):
        assert hidden not in shown.out + shown.err
    return code, shown.out.splitlines()


def _failed(capsys: pytest.CaptureFixture[str], *argv: str) -> str:
    code, lines = _ended(capsys, *argv)
    assert code == 1
    return lines[-1]


@pytest.mark.feature("bus-backup-off-workstation")
def test_the_command_is_registered() -> None:
    assert delegated_cli(["bus-backup"]) is bus_backup.main


@pytest.mark.feature("bus-backup-off-workstation")
def test_a_run_stores_a_copy_restores_it_and_ends_ok(live: Bucket, capsys: pytest.CaptureFixture[str]) -> None:
    code, lines = _ended(capsys, "run")
    assert (code, lines[:-1]) == (0, COUNTS)
    assert lines[-1].startswith("OK ")
    assert lines[-1].endswith(" restored, 2 streams, 3 messages")
    assert live.objects
    assert all(key.startswith("message-server/") for key in live.objects)


@pytest.mark.feature("bus-backup-off-workstation")
def test_a_login_the_server_refuses_a_reader_still_gets_a_whole_copy(
    source: str, live: Bucket, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_BUS_URL", f"nats://single:{LOGIN}@{source}")
    monkeypatch.setattr(nats_batch, "TIMEOUT_S", 0.5)
    code, lines = _ended(capsys, "run")
    assert (code, lines[:-1]) == (0, COUNTS)
    assert lines[-1].endswith(" restored, 2 streams, 3 messages")


@pytest.mark.feature("bus-backup-off-workstation")
def test_a_kept_copy_is_restored_again_without_the_live_server(
    live: Bucket, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    taken = _ended(capsys, "run")
    monkeypatch.delenv("AGENTIHOOKS_BUS_URL")
    assert _ended(capsys, "check") == taken
    assert _ended(capsys, "check", taken[1][-1].split()[1]) == taken


@pytest.mark.feature("bus-backup-off-workstation")
def test_the_throwaway_server_keeps_one_copy_of_a_store_whatever_the_list_says(
    live: Bucket, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_BUS_COPIED_STORES", "names")
    assert bus_backup.main(["run"]) == 0
    assert "copies" not in capsys.readouterr().err


@pytest.mark.feature("bus-backup-off-workstation")
def test_a_damaged_or_lost_part_of_a_copy_fails_the_check(live: Bucket, capsys: pytest.CaptureFixture[str]) -> None:
    _ended(capsys, "run")
    part = next(key for key, data in live.objects.items() if data.startswith(b"[{"))
    live.objects[part] = live.objects[part][:-1] + b" "
    assert _failed(capsys, "check") == f"FAILED: the copy does not restore: {archive.ALTERED}"
    del live.objects[part]
    assert _failed(capsys, "check") == f"FAILED: the copy does not restore: {archive.MISSING}"


@pytest.mark.feature("bus-backup-off-workstation")
def test_a_copy_that_does_not_restore_is_never_the_newest_one(
    live: Bucket, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    differs = {"status": "partial", "lost": {"KV_names": ["digest", "messages"]}}
    monkeypatch.setattr(bus_backup.backup_jetstream, "drill", lambda *_: differs)
    assert _failed(capsys, "run") == "FAILED: the restored copy differs: KV_names in digest and messages"
    assert _failed(capsys, "check") == "FAILED: the store holds no proven copy"


@pytest.mark.feature("bus-backup-off-workstation")
def test_a_stream_the_server_lost_fails_the_run(
    source: str, live: Bucket, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_BUS_URL", f"nats://admin:{LOGIN}@{source}")
    monkeypatch.setenv("AGENTIHOOKS_BACKUP_STREAMS", "KV_names KV_lost")
    assert _failed(capsys, "run") == "FAILED: there is no stream KV_lost"


@pytest.mark.feature("bus-backup-off-workstation")
def test_a_copy_shorter_than_its_stream_fails_the_run_and_is_never_proven(
    live: Bucket, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    async def ended(*_: object) -> None:
        return None

    async def nothing_left(*_: object, **__: object) -> None:
        raise NotFoundError

    monkeypatch.setattr(nats_batch, "_numbered", ended)
    monkeypatch.setattr(JetStreamContext, "get_msg", nothing_left)
    assert _failed(capsys, "run") == "FAILED: AGENTIHOOKS-INBOX: the copy holds 0 messages and the stream 1"
    assert _failed(capsys, "check") == "FAILED: the store holds no proven copy"


@pytest.mark.feature("compose-bus-login-reference")
def test_a_copy_signs_in_with_a_password_its_setting_only_names(
    source: str, bucket: Bucket, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    login = tmp_path / "login"
    login.write_text(f"backup:{LOGIN}\n")
    monkeypatch.setenv("AGENTIHOOKS_BUS_URL", f"nats://{source}")
    monkeypatch.setenv("AGENTIHOOKS_BUS_CREDENTIALS", str(login))
    code, _ = _ended(capsys, "run")
    assert code == 0


@pytest.mark.feature("bus-backup-off-workstation")
@pytest.mark.parametrize("name", ["KV_swarm-records", "KV_swarm-login-records", "KV_hive-credentials"])
def test_a_stream_with_logins_never_reaches_the_store(
    name: str, bucket: Bucket, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(bus_backup.shutil, "which", lambda _: "/bin/true")
    monkeypatch.setenv("AGENTIHOOKS_BACKUP_STREAMS", f"KV_names {name}")
    assert _failed(capsys, "run") == f"FAILED: {name} holds logins and stays out of the object store"
    assert bucket.objects == {}


@pytest.mark.feature("bus-backup-off-workstation")
def test_a_missing_server_program_fails_before_anything_is_copied(
    bucket: Bucket, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(bus_backup.shutil, "which", lambda _: None)
    assert _failed(capsys, "run") == "FAILED: there is no nats-server program to restore a copy with"
    assert bucket.objects == {}


@pytest.mark.feature("bus-backup-off-workstation")
@pytest.mark.parametrize("name", ["AGENTIHOOKS_BUS_URL", "AGENTIHOOKS_BACKUP_STREAMS", "MINIO_ENDPOINT"])
def test_a_missing_setting_is_named(
    name: str, bucket: Bucket, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(bus_backup.shutil, "which", lambda _: "/bin/true")
    monkeypatch.delenv(name)
    assert _failed(capsys, "run") == f"FAILED: {name} is not set"


@pytest.mark.feature("bus-backup-off-workstation")
def test_an_error_from_outside_is_shown_by_its_kind_alone(
    live: Bucket, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    live.down = True
    assert _failed(capsys, "run") == "FAILED: EndpointConnectionError"
    monkeypatch.setenv("AGENTIHOOKS_BUS_CREDENTIALS", os.fspath(tmp_path / PAYLOAD))
    assert _failed(capsys, "run") == "FAILED: FileNotFoundError"


@pytest.mark.feature("bus-backup-off-workstation")
def test_a_throwaway_server_that_ends_at_once_fails_the_check(
    live: Bucket, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _ended(capsys, "run")
    monkeypatch.setattr(bus_backup.shutil, "which", lambda _: "/bin/false")
    assert _failed(capsys, "check") == "FAILED: the throwaway server did not start"


@pytest.mark.feature("bus-backup-off-workstation")
def test_an_unforeseen_error_still_ends_with_the_failed_line(
    live: Bucket, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(bus_backup.backup_jetstream, "drill", lambda *_: {}[PAYLOAD])
    assert _failed(capsys, "run") == "FAILED: KeyError"


@pytest.mark.feature("bus-backup-off-workstation")
def test_a_failed_run_names_the_step_and_the_stream_it_was_in(
    live: Bucket, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    read = JetStreamContext.get_msg

    async def silent_on_names(js: JetStreamContext, stream: str, **request: Any) -> api.RawStreamMsg:
        if stream == "KV_names":
            raise NatsTimeout
        return await read(js, stream, **request)

    monkeypatch.setattr(JetStreamContext, "get_msg", silent_on_names)
    assert bus_backup.main(["run"]) == 1
    shown = capsys.readouterr()
    assert shown.out.splitlines() == ["FAILED: TimeoutError"]
    assert shown.err.splitlines() == [
        "reading AGENTIHOOKS-INBOX",
        "storing 1 messages of AGENTIHOOKS-INBOX",
        "counted AGENTIHOOKS-INBOX: 1 messages stored, the stream holds 1 of them and 0 ended since",
        "reading KV_names",
    ]


@pytest.mark.feature("bus-backup-off-workstation")
def test_a_throwaway_server_that_ignores_the_stop_is_killed(
    live: Bucket, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _ended(capsys, "run")
    stubborn, pid = tmp_path / "nats-server", tmp_path / "pid"
    stubborn.write_text(f"#!/bin/sh\ntrap '' TERM\necho $$ > {pid}\nexec sleep 60\n")
    stubborn.chmod(0o755)
    monkeypatch.setattr(bus_backup.shutil, "which", lambda _: str(stubborn))
    monkeypatch.setattr(bus_backup, "START_S", 1.0)
    monkeypatch.setattr(bus_backup, "STOP_S", 0.2)
    assert _failed(capsys, "check") == "FAILED: the throwaway server did not start"
    with pytest.raises(ProcessLookupError):
        os.kill(int(pid.read_text()), 0)
