from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

RELEASE = "2.17.1613"
RELEASE_COMMIT = "a36eeba23a9dbabf2a3ac8ff0c1b4d3fb9e7ffad"


@pytest.mark.feature("handled-reader-positions")
@pytest.mark.timeout(300)
def test_released_swarm_reopens_at_its_saved_reader_position(tmp_path: Path) -> None:
    from tests.events.nats_server import running

    source = Path(__file__).resolve().parents[2]
    subprocess.run(
        ["git", "diff", "--exit-code", RELEASE_COMMIT, "HEAD", "--", "scripts", "hooks", "profiles", "pyproject.toml"],
        cwd=source,
        check=True,
    )
    home = tmp_path / "home"
    home.mkdir()
    child = {
        "PATH": os.environ["PATH"],
        "HOME": str(home),
        "AGENTIHOOKS_HOME": str(home / ".agentihooks"),
        "CLAUDE_CONFIG_DIR": str(home / ".claude"),
        "CODEX_HOME": str(home / ".codex"),
        "COPILOT_HOME": str(home / ".copilot"),
        "XDG_CONFIG_HOME": str(home / ".config"),
        "XDG_RUNTIME_DIR": str(tmp_path / "runtime"),
        "GH_CONFIG_DIR": os.environ.get("GH_CONFIG_DIR", str(Path.home() / ".config" / "gh")),
        "LEDGER_DIR": str(tmp_path / "ledger"),
        "AGENTIHOOKS_SWARM_DATABASE_URL": "",
        "AGENTIHOOKS_SWARM_STORE": "records",
        "AGENTIHOOKS_SWARM_STORE_CREATE": "1",
        "AGENTIHOOKS_BUS": "nats",
        "AGENTIHOOKS_BUS_REPLICAS": "1",
        "AGENTIHOOKS_DEPLOYMENT": "local",
        "PYTHONUNBUFFERED": "1",
    }
    with running(tmp_path / "nats") as url:
        child["AGENTIHOOKS_BUS_URL"] = url
        result = subprocess.run(
            [sys.executable, "-I", str(Path(__file__).resolve()), str(source)],
            env=child,
            cwd=tmp_path,
            capture_output=True,
            text=True,
            timeout=240,
        )
    receipt = Path(os.environ.get("PROOF_REPORT_DIR", str(tmp_path))) / "reader-positions-release.txt"
    receipt.parent.mkdir(parents=True, exist_ok=True)
    receipt.write_text(result.stdout + result.stderr)
    print(result.stdout)
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"reader positions CI reopen passed: release={RELEASE}" in result.stdout


def command(*args: str) -> None:
    code = (
        "import sys; from scripts.swarm import cli; "
        "parser = cli.build_parser(); parser.set_defaults(tick=lambda *_: []); "
        "cli.build_parser = lambda: parser; sys.exit(cli.main(sys.argv[1:]))"
    )
    result = subprocess.run(
        [sys.executable, "-I", "-c", code, *args],
        capture_output=True,
        text=True,
        timeout=90,
    )
    print(result.stdout)
    assert result.returncode == 0, result.stdout + result.stderr


def readers_for(bus: Any, store: Any, proof: str, durable: str) -> Any:
    from scripts.events.nats_readers import Readers

    def states(swarms: list[str]) -> dict[str, str]:
        assert swarms == [proof]
        return {proof: store.config(proof).state}

    return Readers(bus._loop.run, bus._js, bus.state("hub-versions"), states, (durable,), bus.state("hub-leases"))


def retire(readers: Any, proof: str) -> None:
    assert readers.select([proof]) == []
    worker = readers._worker
    assert worker is not None
    worker.join(60)
    assert not worker.is_alive()


def probe(source: Path) -> None:
    import time
    import uuid
    from contextlib import closing
    from dataclasses import replace
    from importlib.metadata import version
    from urllib.parse import urlparse

    from nats.errors import TimeoutError as NatsTimeout
    from nats.js import api
    from nats.js.errors import NotFoundError

    from scripts.events import nats as backend
    from scripts.events.config import BusConfig
    from scripts.events.envelope import Envelope
    from scripts.events.nats_legacy import EVENTS_MAX_AGE_S
    from scripts.events.subjects import consumer_name, stream_name, subject
    from scripts.swarm import naming
    from scripts.swarm.store import connect
    from scripts.swarm_ledger import new_ledger, storage

    config = BusConfig.from_environ()
    assert config.backend == "nats" and urlparse(config.url).hostname == "127.0.0.1"
    assert not os.environ["AGENTIHOOKS_SWARM_DATABASE_URL"]
    assert Path(os.environ["LEDGER_DIR"]).is_relative_to(Path.cwd())
    assert Path(backend.__file__).resolve().is_relative_to(source)
    store = connect()
    proof = naming.proof_slug(
        {"AGENTIHOOKS_AGENT_NAME": "engineer@323133-32331", "AGENTIHOOKS_SWARM_TASK": "t-handled-positions-one-place"},
        store.slugs(),
    )
    new_ledger.create(
        proof,
        {
            "title": "Reader positions release proof",
            "phases": [{"title": "Reader resume", "description": "Observe the saved reader floor"}],
        },
        size="swarm",
    )
    assert not storage.shared()
    command(
        proof,
        "create",
        "--repo",
        str(source),
        "--max-eng-agents",
        "0",
        "--max-ci-agents",
        "0",
        "--max-plan-agents",
        "0",
    )
    config = replace(config, scoped=True)
    durable = "hub-reader-proof"
    consumer = consumer_name(durable)
    stream = stream_name(proof, "EVENTS")
    topic = subject(proof, "events", "reader", "proof")
    handled, pending = uuid.uuid4().hex, uuid.uuid4().hex
    key = f"reader-position.{stream}.{consumer}"

    with closing(backend.open_bus(config)) as bus:
        run, js = bus._loop.run, bus._js
        run(
            js.add_stream(
                config=api.StreamConfig(
                    name=stream, subjects=[subject(proof, "events") + ".>"], max_age=EVENTS_MAX_AGE_S
                )
            )
        )
        readers = readers_for(bus, store, proof, durable)
        assert readers.select([proof]) == [proof]
        assert bus.state("hub-leases").get(key) is None
        assert bus.state("hub-versions").get(key) is None
        run(
            js.add_consumer(
                stream,
                config=api.ConsumerConfig(
                    durable_name=consumer, filter_subject=topic, ack_policy=api.AckPolicy.EXPLICIT
                ),
            )
        )
        reader = run(js.pull_subscribe(topic, durable=consumer, stream=stream))
        first = Envelope(
            handled, "reader.proof", proof, "reader", "position", 1, int(time.time() * 1000), "reader-proof", {}
        )
        saved_floor = run(js.publish(topic, first.encode(), headers={backend.MSG_ID: handled})).seq
        messages = run(reader.fetch(1, timeout=5))
        assert [Envelope.decode(message.data).id for message in messages] == [handled]
        run(messages[0].ack_sync(timeout=5))
        info = run(js.consumer_info(stream, consumer))
        assert info.ack_floor is not None and info.ack_floor.stream_seq == saved_floor
        second = Envelope(
            pending, "reader.proof", proof, "reader", "position", 2, int(time.time() * 1000), "reader-proof", {}
        )
        pending_sequence = run(js.publish(topic, second.encode(), headers={backend.MSG_ID: pending})).seq
        command(proof, "stop", "--now")
        assert store.config(proof).state == "stopped"
        retire(readers, proof)
        saved = bus.state("hub-leases").get(key)
        assert saved is not None and int(saved.value) == saved_floor
        assert bus.state("hub-versions").get(key) is None
        with pytest.raises(NotFoundError):
            run(js.consumer_info(stream, consumer))
        run(js.stream_info(stream))

    command(proof, "reopen")
    assert store.config(proof).state == "running"
    with closing(backend.open_bus(config)) as bus:
        run, js = bus._loop.run, bus._js
        readers = readers_for(bus, store, proof, durable)
        assert readers.select([proof]) == [proof]
        resumed_at = readers.resume(stream, durable)
        assert resumed_at == saved_floor + 1 and pending_sequence >= resumed_at
        run(
            js.add_consumer(
                stream,
                config=api.ConsumerConfig(
                    durable_name=consumer,
                    filter_subject=topic,
                    ack_policy=api.AckPolicy.EXPLICIT,
                    deliver_policy=api.DeliverPolicy.BY_START_SEQUENCE,
                    opt_start_seq=resumed_at,
                ),
            )
        )
        reader = run(js.pull_subscribe(topic, durable=consumer, stream=stream))
        messages = run(reader.fetch(1, timeout=5))
        assert [Envelope.decode(message.data).id for message in messages] == [pending]
        run(messages[0].ack_sync(timeout=5))
        try:
            extra = run(reader.fetch(1, timeout=0.25))
        except NatsTimeout:
            extra = []
        assert not extra
        command(proof, "stop", "--now")
        assert store.config(proof).state == "stopped"
        retire(readers, proof)
        saved = bus.state("hub-leases").get(key)
        assert saved is not None and int(saved.value) == pending_sequence
        assert bus.state("hub-versions").get(key) is None
        run(js.stream_info(stream))

    print(
        f"reader positions CI reopen passed: release={RELEASE} installed={version('agentihooks')} swarm={proof} "
        f"saved_floor={saved_floor} resumed_at={resumed_at} received=pending replayed=0 "
        "legacy_position=absent stream_retained=true"
    )


if __name__ == "__main__":
    probe(Path(sys.argv[1]))
