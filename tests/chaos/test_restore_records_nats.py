import argparse
import json
import os
from pathlib import Path
from typing import Any

import pytest

from scripts.events.config import CREDENTIALS_ENV, URL_ENV
from tests.chaos.journal import read
from tests.chaos.restore import LoadedRestore
from tests.events.nats_server import binary

SET = "20261223T180705Z-records.records.gz"
SCRIPT = """
import json, os, re, time
from pathlib import Path
import nats

NAME = re.compile(r"(\\d{8}T\\d{6}Z)-(\\w+)\\.records\\.gz")
FOLDER = Path(os.environ["RECORDS_FOLDER"])

class Failed(SystemExit):
    pass

def chosen(name=""):
    return FOLDER / (name or max(path.name for path in FOLDER.iterdir()))

def kept(path):
    return json.loads(path.read_text())

def streams_of(path):
    return kept(path)["streams"]

def held(path):
    return [({"s": one["s"], "end": one.get("end")}, b"v") for one in kept(path)["records"]]

def life_left(head):
    return head["end"] and head["end"] - time.time()

async def connect():
    assert "AGENTIHOOKS_BUS_CREDENTIALS" not in os.environ
    return await nats.connect(os.environ["AGENTIHOOKS_BUS_URL"])

async def ask(nc, call, body):
    return json.loads((await nc.request("$JS.API." + call, json.dumps(body).encode(), timeout=5)).data)

async def load(path):
    if kept(path).get("refused"):
        raise Failed("the server refused a batch")
    nc = await connect()
    for one in kept(path)["records"]:
        if not one.get("end") and not one.get("dropped"):
            await nc.jetstream().publish(one["s"], b"v")
    await nc.close()
"""


def _stream(bucket: str) -> dict[str, Any]:
    return {
        "name": f"KV_{bucket}",
        "subjects": [f"$KV.{bucket}.>"],
        "num_replicas": 3,
        "metadata": {"_nats.level": "1"},
    }


def _loaded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, **changed: Any) -> tuple[LoadedRestore, dict[str, Any]]:
    records = [
        {"s": "$KV.rows.k.one"},
        {"s": "$KV.rows.k.two", **changed.pop("two", {})},
        {"s": "$KV.rows.p.one.g.0"},
        {"s": "$KV.logins.k.one"},
    ]
    sets, folder = tmp_path / "sets", tmp_path / "drill"
    sets.mkdir()
    folder.mkdir()
    streams = {bucket: _stream(bucket) for bucket in ("rows", "logins")}
    (sets / SET).write_text(json.dumps({"streams": streams, "records": records, **changed}))
    (tmp_path / "records.py").write_text(SCRIPT)
    monkeypatch.setenv("RECORDS_FOLDER", str(sets))
    monkeypatch.setenv(CREDENTIALS_ENV, "a production login")
    monkeypatch.delenv(URL_ENV, raising=False)
    args = argparse.Namespace(records=str(tmp_path / "records.py"), records_set="", nats_server=binary(), swarm="chaos")
    drill = LoadedRestore(args, folder)
    drill.server.start()
    try:
        drill.before_fleet()
    finally:
        drill.server.stop()
    return drill, {record["kind"]: record for record in read(folder)}


@pytest.mark.feature("chaos-restore-drill-records-set")
def test_a_kept_set_is_loaded_with_one_copy_and_its_counts_equal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    drill, stages = _loaded(tmp_path, monkeypatch)
    assert stages["captured"]["set_id"] == SET
    assert stages["captured"]["at"] == 1798049225000
    assert stages["restored"]["streams"] == 2
    assert (stages["verified"]["status"], stages["verified"]["lost"]) == ("verified", {})
    assert drill.counts["rows"] == {
        "keys": 2,
        "keys_expired": 0,
        "keys_restored": 2,
        "parts": 1,
        "parts_expired": 0,
        "parts_restored": 1,
    }
    assert os.environ[CREDENTIALS_ENV] == "a production login"
    assert URL_ENV not in os.environ


@pytest.mark.feature("chaos-restore-drill-records-set")
def test_a_record_that_ended_after_the_backup_is_told_apart_from_a_lost_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    drill, stages = _loaded(tmp_path, monkeypatch, two={"end": 1})
    assert stages["verified"]["status"] == "verified"
    assert (drill.counts["rows"]["keys_expired"], drill.counts["rows"]["keys_restored"]) == (1, 1)


@pytest.mark.feature("chaos-restore-drill-records-set")
def test_a_lost_record_is_not_verified(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _, stages = _loaded(tmp_path, monkeypatch, two={"dropped": True})
    assert (stages["verified"]["status"], stages["verified"]["lost"]) == ("partial", {"rows": ["keys"]})


@pytest.mark.feature("chaos-restore-drill-records-set")
def test_a_refused_load_is_journalled_as_a_failed_restore(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _, stages = _loaded(tmp_path, monkeypatch, refused=True)
    assert stages["restored"]["error"] == "the server refused a batch"
    assert stages["verified"]["status"] == "failed"
