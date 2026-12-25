"""Every process of a swarm whose keys are in NATS works with no Redis URL and no Redis server."""

import argparse
import json
import os
import subprocess
import sys
import threading
import urllib.error
import urllib.request
from collections.abc import Iterator
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import import_module
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest
import yaml
from redis.exceptions import ConnectionError as Unreachable

from scripts.events import nkey
from scripts.events.config import BusConfig
from scripts.events.factory import open_bus
from scripts.feature_checks import swarm_without_redis
from scripts.hive import nats_grant, nats_trust
from scripts.inbox.record_client import BUCKET, GATE, LOGIN_BUCKET, ON_RECORDS, ON_REDIS, StoreClient, open_records
from scripts.inbox.record_store import Answering
from scripts.instruction_register import cli as instructions
from scripts.instruction_register.fakes import MemorySource
from scripts.instruction_register.model import Instruction
from scripts.instruction_register.redis_store import RedisVectorStore
from scripts.storage.errors import StoreGone
from scripts.swarm_v2.api import health
from scripts.swarm_v2.standby import Standby
from tests.codex_fakes import BAO_URL
from tests.events.nats_server import free_port
from tests.hive.test_invite import Bao
from tests.hive.test_nats_grant import (
    _user_creds,  # pyright: ignore[reportPrivateUsage]
)
from tests.hive.test_nats_grant import signer as signer

pytestmark = [pytest.mark.wall_clock, pytest.mark.xdist_group("nats-inbox")]

auth: Any = import_module("scripts.hive.auth")
cli: Any = import_module("scripts.hive.cli")
config: Any = import_module("scripts.hive.config")
control_service: Any = import_module("scripts.swarm_v2.control_service")
controller: Any = import_module("scripts.swarm.controller")
inbox_store: Any = import_module("scripts.inbox.store")
publications: Any = import_module("scripts.swarm_v2.herdr.publications")
registry: Any = import_module("scripts.hive.registry")
scheduler_service: Any = import_module("scripts.scheduler.service")
scope: Any = import_module("scripts.hive.scope")
store: Any = import_module("scripts.swarm.store")
CHECKOUT = Path(__file__).resolve().parents[2]
SLUG = "rig"
SEAT = f"engineer@{SLUG}"
URLS = ("REDIS_URL", "AGENTIHOOKS_SWARM_REDIS_URL", "AGENTIHOOKS_HIVE_REDIS_URL")
BEAT = """
import os
from scripts.hive import cli, daemon
daemon.beat(daemon.clients(cli.redis_client())[0], os.environ["AGENTIHOOKS_HIVE_ID"])
"""
HIVE = """
import sys
from scripts.hive import cli
raise SystemExit(cli.main(sys.argv[1:]))
"""
PASS = """
import sys
from scripts.swarm import controller
raise SystemExit(controller.main(sys.argv[1:]))
"""


@pytest.fixture
def asked(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The connections to a Redis server this process tried to open; none is ever opened."""
    from redis import connection

    found: list[str] = []

    def refuse(self: Any, *_: Any, **__: Any) -> None:
        found.append(type(self).__name__)
        raise Unreachable("there is no Redis")

    monkeypatch.setattr(connection.AbstractConnection, "connect", refuse)
    return found


@pytest.fixture
def swarm(
    signer: nats_grant.Signer, asked: list[str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> Iterator[StoreClient]:
    """The store's client in a process that knows NATS and no Redis, after the keys moved."""
    login = _user_creds(signer.account, "admin")
    bus = open_bus(BusConfig(backend="nats", url=signer.url, credentials=login))
    records = Answering(bus, BUCKET, LOGIN_BUCKET)
    records.provision()
    records.run(lambda step: step.put(GATE, ON_RECORDS.encode()))
    for name in URLS:
        monkeypatch.delenv(name, raising=False)
    for name, value in {
        "AGENTIHOOKS_SWARM_STORE": "records",
        "AGENTIHOOKS_BUS": "nats",
        "AGENTIHOOKS_BUS_URL": signer.url,
        "AGENTIHOOKS_BUS_BIND": "1",
        "AGENTIHOOKS_BUS_CREDENTIALS": login,
        "AGENTIHOOKS_HOME": str(tmp_path / ".agentihooks"),
    }.items():
        monkeypatch.setenv(name, value)
    pooled: Any = store._pooled_client  # pyright: ignore[reportPrivateUsage]
    pooled.cache_clear()
    client: Any = store.redis_client()
    assert isinstance(client, StoreClient)
    yield client
    pooled.cache_clear()
    bus.close()


def environ(home: Path, **more: str) -> dict[str, str]:
    kept = ("PATH", "LANG", "LD_LIBRARY_PATH")
    taken = {name: value for name, value in os.environ.items() if name in kept or name.startswith("AGENTIHOOKS_")}
    return {**taken, "HOME": str(home), "AGENTIHOOKS_HOME": str(home / ".agentihooks"), **more}


def run(home: Path, *command: str, given: str = "", **more: str) -> str:
    done = subprocess.run(
        [sys.executable, *command],
        cwd=CHECKOUT,
        env=environ(home, **more),
        input=given,
        capture_output=True,
        text=True,
        timeout=100,
    )
    assert done.returncode == 0, (done.stdout + done.stderr)[-3000:]
    return done.stdout


def hooked(home: Path, call: str, **worker: str) -> str:
    """What a real hook prints. One that gave up on a NATS slower than its short limit says so with a mark, and is asked
    again."""
    for _ in range(5):
        told = run(home, "-m", "hooks", given=call, **worker)
        gave_up = [*(home / ".agentihooks" / "swarm").glob("nats-*")]
        if told or not gave_up:
            return told
        for mark in gave_up:
            mark.unlink()
    return ""


@pytest.mark.feature("swarm-without-redis")
def test_a_controller_pass_and_its_probes_need_no_redis(swarm: StoreClient, tmp_path: Path) -> None:
    assert '"outcome": "ok"' in run(tmp_path, "-c", PASS, "run", "--once")


@pytest.mark.feature("swarm-without-redis")
def test_the_controller_serves_readiness_and_health_and_the_standby_does_too(
    swarm: StoreClient, asked: list[str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    held: Any = store.RedisStore(swarm)
    held.create(store.SwarmConfig(SLUG, "agentihooks", 2, 0))
    key = tmp_path / "launch.key"
    key.write_bytes(b"k" * 32)
    for name, value in {
        control_service.KEY_ID_ENV: "launch-1",
        control_service.KEY_FILE_ENV: str(key),
        control_service.PORT_ENV: str(free_port()),
        control_service.SWARM_ENV: SLUG,
        control_service.CREDENTIAL_ENV: auth.issue_controller(swarm),
        "SWARM_HIVE_ID": "hive-fixture",
    }.items():
        monkeypatch.setenv(name, value)
    hosted: list[Any] = []
    host: Any = control_service.host

    def keep_host(*args: Any) -> Any:
        hosted.append(host(*args))
        return hosted[0]

    monkeypatch.setattr(control_service, "host", keep_host)
    for name in ("fill", "classifier"):
        monkeypatch.setattr(f"scripts.operator_env.{name}", Mock(return_value=[]))
    seen: dict[str, Any] = {}

    def tick(*_: Any, **__: Any) -> dict[str, list[str]]:
        port = hosted[0].server.server_address[1]
        for path in (health.LIVE_PATH, health.READY_PATH):
            with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=10) as answer:
                seen[path] = json.loads(answer.read())
        return {SLUG: ["ticked"]}

    monkeypatch.setattr(controller, "run_once", tick)
    assert controller.main(["run", "--once"]) == 0
    assert seen[health.READY_PATH] == {"redis": "ok"} and seen[health.LIVE_PATH]
    assert Standby(held, SLUG).route("GET", health.READY_PATH, "", None) == (200, {"redis": "ok"})
    assert asked == []


@pytest.mark.feature("swarm-without-redis")
def test_readiness_fails_once_nats_is_gone(swarm: StoreClient, asked: list[str]) -> None:
    from scripts.swarm_v2.api import readiness

    assert readiness.available(swarm)
    records = Mock()
    records.get.side_effect = StoreGone("nats is unreachable")
    swarm.store.records = records
    assert not readiness.available(swarm)
    assert asked == []


@pytest.fixture
def endpoint(
    swarm: StoreClient, signer: nats_grant.Signer, monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[str, dict[str, str]]]:
    """hive serve as its workload runs it, with a signer and no NATS login of its own, and one member's grant."""
    member = auth.mint(swarm, "laptop", store.DEFAULT_URL)
    listed = replace(signer, member_swarms={member["id"]: (SLUG,)})
    monkeypatch.setattr(cli, "_signer", lambda: listed)
    monkeypatch.setattr(cli, "_sweep_logins", lambda: None)
    monkeypatch.setattr(cli.ledger_ca, "served", lambda: None)
    made: list[ThreadingHTTPServer] = []
    begun = threading.Event()
    make = cli.server.make_server

    def keep(*args: Any, **kwargs: Any) -> ThreadingHTTPServer:
        made.append(make(*args, **kwargs))
        begun.set()
        return made[0]

    monkeypatch.setattr(cli.server, "make_server", keep)
    for name in ("AGENTIHOOKS_BUS_CREDENTIALS", "AGENTIHOOKS_BUS_URL", "AGENTIHOOKS_BUS"):
        monkeypatch.delenv(name)
    pooled: Any = store._pooled_client  # pyright: ignore[reportPrivateUsage]
    pooled.cache_clear()
    given = argparse.Namespace(tls_cert=None, tls_key=None, redis_url=None, host="127.0.0.1", port=0)
    serve: Any = cli._serve  # pyright: ignore[reportPrivateUsage]
    thread = threading.Thread(target=serve, args=(given,), daemon=True)
    thread.start()
    assert begun.wait(60)
    yield f"http://127.0.0.1:{made[0].server_address[1]}", member
    made[0].shutdown()
    made[0].server_close()
    thread.join(10)


@pytest.mark.feature("swarm-without-redis")
def test_a_hive_joins_beats_and_is_removed(
    swarm: StoreClient, endpoint: tuple[str, dict[str, str]], tmp_path: Path
) -> None:
    url, member = endpoint
    home = tmp_path / "hive"
    joining = {
        "AGENTIHOOKS_HOME": str(home / ".agentihooks"),
        "AGENTIHOOKS_HIVE_URL": url,
        "AGENTIHOOKS_HIVE_LEDGER_CREDENTIAL": member["ledger_credential"],
    }
    assert cli.refresh_env(joining) == member["id"]
    lines = (home / ".agentihooks" / auth.ENV_FILE).read_text().splitlines()
    saved = dict(line.partition("=")[::2] for line in lines)
    assert saved["AGENTIHOOKS_BUS_CREDENTIALS"]
    del saved["AGENTIHOOKS_HIVE_REDIS_URL"]
    run(home, "-c", BEAT, **{**saved, "AGENTIHOOKS_DEPLOYMENT": "distributed"})
    beaten: Any = registry.show(swarm, member["id"])
    assert beaten["heartbeat_at"]

    auth.revoke(swarm, member["id"])
    with pytest.raises(auth.HiveError, match="belongs to no hive member"):
        cli.refresh_env(joining)


class VaultCalls(BaseHTTPRequestHandler):
    """An OpenBao over HTTP, as a command in a process of its own reaches it."""

    vault: Bao

    def _answer(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        asked_for = urllib.request.Request(f"{BAO_URL}{self.path}", data=self.rfile.read(length) or None)
        try:
            found: bytes = self.vault(asked_for).read()
            self.send_response(200)
        except urllib.error.HTTPError as refused:
            found = refused.read()
            self.send_response(refused.code)
        self.send_header("Content-Length", str(len(found)))
        self.end_headers()
        self.wfile.write(found)

    do_GET = do_POST = _answer

    def do_DELETE(self) -> None:
        self.vault.records.pop(self.path.removeprefix("/v1/secret/metadata/"), None)
        self.send_response(204)
        self.end_headers()

    def log_message(self, format: str, *args: Any) -> None:
        return


@pytest.fixture
def vault(
    swarm: StoreClient, signer: nats_grant.Signer, monkeypatch: pytest.MonkeyPatch
) -> Iterator[dict[str, dict[str, Any]]]:
    """The records of an OpenBao that holds the hub signer, and a process with its address and no NATS login."""
    held: Any = Bao(
        {
            nats_trust.SIGNER_PATH: {
                "operator_seed": signer.operator.seed,
                "account_seed": signer.account.seed,
                "system_seed": nkey.create(nkey.ACCOUNT).seed,
                "system_credentials": signer.system_credentials,
                "url": signer.url,
            }
        }
    )
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), type("Calls", (VaultCalls,), {"vault": held}))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    for name in ("AGENTIHOOKS_BUS_CREDENTIALS", "AGENTIHOOKS_BUS_URL", "AGENTIHOOKS_BUS_BIND", "AGENTIHOOKS_BUS"):
        monkeypatch.delenv(name)
    for name, value in {
        nats_grant.SIGNER_ENV: nats_trust.SIGNER_PATH,
        nats_grant.TRUSTED_OPERATOR_ENV: signer.operator.public,
        "AGENTIHOOKS_NATS_SIGNER_SYNC": "",
    }.items():
        monkeypatch.setenv(name, value)
    yield {
        "records": held.records,
        "environ": {"OPENBAO_URL": f"http://127.0.0.1:{httpd.server_port}", "OPENBAO_TOKEN": "t"},
    }
    httpd.shutdown()
    httpd.server_close()


@pytest.mark.feature("swarm-without-redis")
def test_hive_scope_lists_the_members_it_reads_from_nats(
    swarm: StoreClient, vault: dict[str, dict[str, Any]], tmp_path: Path
) -> None:
    member = auth.mint(swarm, "laptop", store.DEFAULT_URL)["id"]
    told = run(tmp_path, "-c", HIVE, "scope", "--swarm", SLUG, **vault["environ"])
    assert f"wrote member_swarms for {member}" in told
    assert vault["records"][nats_trust.SIGNER_PATH]["member_swarms"] == {member: [SLUG]}


@pytest.mark.feature("swarm-without-redis")
def test_nats_trust_reads_and_writes_the_revocations_in_nats(
    swarm: StoreClient, signer: nats_grant.Signer, vault: dict[str, dict[str, Any]], tmp_path: Path
) -> None:
    ended = nkey.create(nkey.USER).public
    swarm.hset(nats_grant.REVOKED, ended, nats_grant.FOR_GOOD)
    users, values = tmp_path / "users.yaml", tmp_path / "trust.yaml"
    listed = {"users": [{"user": "api", "openbao": "k8s/api"}], "retired": [{"user": "old", "openbao": "k8s/old"}]}
    users.write_text(yaml.safe_dump(listed))
    given = ("--users", str(users), "--url", signer.url, "--values", str(values))
    run(tmp_path, "-c", HIVE, "nats-trust", *given, **vault["environ"])
    retired = nats_trust.service_user(signer.account, "old").public
    preloaded = yaml.safe_load(values.read_text())["config"]["merge"]["resolver_preload"][signer.account.public]
    assert set(nkey.claims(preloaded)["nats"]["revocations"]) == {ended, retired}
    assert set(swarm.hgetall(nats_grant.REVOKED)) == {ended, retired}
    assert vault["records"]["k8s/api"]["credentials"]


@pytest.mark.feature("swarm-without-redis")
def test_redis_users_are_skipped_once_no_redis_answers(swarm: StoreClient, asked: list[str]) -> None:
    grant = auth.mint(swarm, "laptop", store.DEFAULT_URL)
    tried = len(asked)
    assert auth.refresh(swarm, grant["ledger_credential"], store.DEFAULT_URL)["id"] == grant["id"]
    auth.regrant(swarm)
    auth.revoke(swarm, grant["id"])
    assert tried > 0 and len(asked) == tried


@pytest.mark.feature("swarm-without-redis")
def test_an_item_is_sent_and_a_real_hook_delivers_it(swarm: StoreClient, asked: list[str], tmp_path: Path) -> None:
    held: Any = store.RedisStore(swarm)
    held.create(store.SwarmConfig(SLUG, "agentihooks", 2, 0))
    name = held.next_name(SLUG, "eng")
    held.put_agent(SLUG, store.AgentRecord(name, "eng", "t1", seat=SEAT, state="working"))
    inbox = inbox_store.connect()
    item = inbox.send(f"master@{SLUG}", name, "carry on without Redis")
    assert [found.id for found in inbox.open_items(name)] == [item.id]
    assert asked == []
    brief_read = tmp_path / ".agentihooks" / "first-read" / "s1"
    brief_read.parent.mkdir(parents=True, exist_ok=True)
    brief_read.touch()
    call = {
        "hook_event_name": "PreToolUse",
        "session_id": "s1",
        "cwd": str(tmp_path),
        "tool_name": "Read",
        "tool_input": {"file_path": "/etc/hostname"},
        "tool_use_id": "u1",
    }
    worker = {"AGENTIHOOKS_SWARM": SLUG, "AGENTIHOOKS_AGENT_NAME": name, "AGENTIHOOKS_SWARM_LANE": "eng"}
    assert "carry on without Redis" in hooked(tmp_path, json.dumps(call), **worker)


def relayed(home: Path, swarm: StoreClient) -> list[tuple[str, str]]:
    """What the relay script of a stopping session sent. One that gave up on a slow NATS is run again."""
    call = {"hook_event_name": "Stop", "session_id": "s1", "last_assistant_message": "finished"}
    relaying = {"AGENTICORE_CORRELATION_ID": "c1", "AGENTICORE_EVENT_STREAM": "1", "REDIS_KEY_PREFIX": "proof"}
    for _ in range(5):
        run(home, "hooks/observability/event_relay.py", given=json.dumps(call), **relaying)
        sent = [(row["event_type"], row["content"]) for _, row in swarm.xrange("proof:events:c1")]
        gave_up = [*(home / ".agentihooks" / "swarm").glob("nats-*")]
        if not gave_up:
            return sent
        swarm.delete("proof:events:c1")
        for mark in gave_up:
            mark.unlink()
    return []


@pytest.mark.feature("swarm-without-redis")
def test_the_event_relay_script_sends_its_events_to_nats(swarm: StoreClient, asked: list[str], tmp_path: Path) -> None:
    assert relayed(tmp_path, swarm) == [("assistant_text", "finished"), ("done", "")]
    assert 0 < swarm.ttl("proof:events:c1") <= 3600
    assert asked == []


@pytest.mark.feature("swarm-without-redis")
def test_the_instructions_command_reads_the_register_in_nats(swarm: Any, asked: list[str]) -> None:
    RedisVectorStore(swarm).put("rules", Instruction("old", "old rule"), (1.0, 0.0))
    engine = instructions.build(MemorySource({}))
    assert [found.instruction.ref for found in engine.store.nearest("rules", (1.0, 0.0), 1)] == ["old"]
    assert asked == []


@pytest.mark.feature("swarm-without-redis")
def test_the_ways_into_the_store_take_no_url(
    swarm: StoreClient, asked: list[str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    assert publications.connect({}).redis.ping()
    assert publications.connect({"AGENTIHOOKS_SWARM_REDIS_URL": "redis://127.0.0.1/0"}).slugs() == []
    member = {
        "AGENTIHOOKS_HIVE_ID": "m1",
        "AGENTIHOOKS_HIVE_URL": "https://hive",
        "AGENTIHOOKS_DEPLOYMENT": "distributed",
        "AGENTIHOOKS_SWARM_STORE": "records",
    }
    assert scope.member(member) == "m1"
    assert scope.member({**member, "AGENTIHOOKS_SWARM_REDIS_URL": store.DEFAULT_URL}) == "m1"
    assert scope.member({**member, "AGENTIHOOKS_HIVE_ID": "", "AGENTIHOOKS_SWARM_REDIS_URL": store.DEFAULT_URL}) == ""
    assert scope.member({**member, "AGENTIHOOKS_DEPLOYMENT": "local"}) == ""
    assert scope.member({**member, "AGENTIHOOKS_SWARM_STORE": ""}) == "m1"
    assert scope.member({**member, "AGENTIHOOKS_SWARM_STORE": "redis"}) == ""
    assert config.REDIS_URL_ENV not in config.required_names()
    started = Mock()
    monkeypatch.setattr(scheduler_service.subprocess, "Popen", started)
    monkeypatch.setattr(scheduler_service, "_unit_owns", Mock(return_value=False))
    assert scheduler_service.ensure_running({"AGENTIHOOKS_SWARM_STORE": "records", "HOME": str(tmp_path)})
    started.assert_called_once()
    assert asked == []


@pytest.mark.feature("swarm-without-redis")
def test_the_live_check_reads_the_keys_with_no_redis(
    swarm: StoreClient, asked: list[str], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert swarm_without_redis.main() == 0
    assert "read from NATS with no Redis" in capsys.readouterr().out
    records: Answering = open_records()
    records.run(lambda step: step.put(GATE, ON_REDIS.encode()))
    assert swarm_without_redis.main() == 0
    assert "still needs one" in capsys.readouterr().out
    monkeypatch.setenv("AGENTIHOOKS_BUS", "redis")
    with pytest.raises(StoreGone):
        swarm_without_redis.main()
    assert asked == []


@pytest.mark.feature("swarm-without-redis")
def test_the_scheduler_runs_and_drops_a_wake_nobody_waits_for(swarm: StoreClient, asked: list[str]) -> None:
    from scripts.events.redis_state import AtomicStateStore
    from scripts.scheduler import Scheduler

    scheduler = Scheduler(AtomicStateStore(swarm, "scheduler"))
    entry = scheduler.interval(owner="proof", payload="{}", every=60)
    entry.start(now=100)
    orphan, ending = scheduler.key("wake:orphan"), scheduler.key("wake:ending")
    for key in (orphan, ending):
        swarm.rpush(key, "wake")
    swarm.expire(ending, 600)
    scheduler._reap_wakes(100)  # pyright: ignore[reportPrivateUsage]
    assert (swarm.exists(orphan), swarm.exists(ending)) == (0, 1)
    assert scheduler.get(entry.id).state == "active" and asked == []


@pytest.mark.feature("swarm-without-redis")
def test_the_lab_says_that_it_needs_its_own_redis(swarm: StoreClient, tmp_path: Path) -> None:
    for url in ("", "redis://127.0.0.1:1/0"):
        done = subprocess.run(
            [sys.executable, "-m", "scripts.ci_lab", "scheduler"],
            cwd=CHECKOUT,
            env=environ(tmp_path, CI_LAB_REDIS_URL=url),
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert done.returncode == 1
        assert done.stderr.startswith(
            "the CI lab keeps its queue in a Redis of its own, and none answers at CI_LAB_REDIS_URL"
        )
