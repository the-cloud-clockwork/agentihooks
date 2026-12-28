"""Removing a swarm deletes the task copies every hive keeps of it and leaves every other swarm's copies."""

import json
import time
from pathlib import Path
from typing import Any

import pytest

from scripts.events.record_names import HEADS
from scripts.inbox import exits
from scripts.inbox.records import key_of
from scripts.swarm import cli, fencing, restore_parts
from scripts.swarm.store import RedisStore, SwarmConfig
from scripts.swarm_ledger import ledger_workspace
from tests.inbox.records_backend import opened
from tests.swarm.test_restore_parts_nats import url as url

pytestmark = pytest.mark.unit


@pytest.mark.feature("swarm-remove-deletes-hive-task-copies")
def test_remove_deletes_the_swarm_task_copies_on_every_hive_by_subject_and_keeps_other_swarms(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from tests.store_double import StoreDouble

    redis = StoreDouble()
    store = RedisStore(redis)
    monkeypatch.setattr(cli, "connect", lambda: store)
    monkeypatch.setattr(cli.activity, "default_root", lambda: tmp_path)
    for slug in ("sw", "swx"):
        store.create(SwarmConfig(slug, "/repo", 1, 0))
    copies = {
        (hive, slug): ledger_workspace.task_files_key(hive, slug, "t1")
        for hive in ("h1", "h2")
        for slug in ("sw", "swx")
    }
    for key in copies.values():
        redis.set(key, json.dumps({"progress.md": "step\n"}))
    ledger_workspace.launched_on(store, "sw", "t1", "h1")
    page = 2
    patterns: list[str] = []
    deleted: list[int] = []
    monkeypatch.setattr(restore_parts, "KEYS_AT_ONCE", page)
    key_names = redis.key_names

    def listed(pattern: str) -> list[str]:
        patterns.append(pattern)
        return key_names(pattern)

    def chunked(name: str, *rest: Any) -> None:
        if name == "EVAL" and rest[0] == f"{restore_parts._Lease.drop.__qualname__}.<locals>.body":
            deleted.append(rest[1] - 2)

    def scanned(*args: Any, **kwargs: Any) -> list[str]:
        raise AssertionError("removing a swarm lists matching subjects without scanning records")

    monkeypatch.setattr(redis, "key_names", listed)
    monkeypatch.setattr(redis.server, "on_command", chunked)
    monkeypatch.setattr(redis, "scan_iter", scanned)
    monkeypatch.setattr(redis, "keys", scanned)
    assert cli.main(["sw", "remove"]) == 0
    assert [key for key in copies.values() if redis.exists(key)] == [copies["h1", "swx"], copies["h2", "swx"]]
    assert redis.get(store.key("sw", ledger_workspace.WORK_FOLDER, "t1")) is None
    assert {store.key("sw", "*"), ledger_workspace.task_files_key("*", "sw", "*")} <= set(patterns)
    assert max(deleted) == page
    assert store.slugs() == ["swx"]


@pytest.mark.feature("swarm-remove-reads-own-keys")
def test_removal_reads_no_foreign_records(url: str, monkeypatch: pytest.MonkeyPatch) -> None:
    with opened(url, "remove-own-keys") as redis:
        store = RedisStore(redis)
        store.create(SwarmConfig("sw", "/repo", 1, 0))
        own = {ledger_workspace.task_files_key(hive, "sw", "t1"): "own" for hive in ("h1", "h2")}
        foreign = {ledger_workspace.task_files_key(f"h{number}", "swx", "t1"): "foreign" for number in range(300)}
        for key, value in {**own, **foreign}.items():
            redis.set(key, value)
        records = redis.opens()
        foreign_subjects = {".".join((HEADS, *(key_of(part) for part in key.split(":")))) for key in foreign}
        foreign_reads: list[str] = []
        requested = 0
        notes = records.notes
        by_name = records._by_name

        def observed_notes(root: str) -> dict[str, dict[str, str]]:
            found = notes(root)
            foreign_reads.extend(foreign_subjects.intersection(found))
            return found

        async def observed_requests(names: list[str]) -> Any:
            nonlocal requested
            requested += len(names)
            return await by_name(names)

        def measured(place: Any, name: str, listing: bool = False) -> None:
            call = getattr(place, name)

            def observed(*args: Any, **kwargs: Any) -> Any:
                started, before, read_before = time.perf_counter(), requested, len(foreign_reads)
                try:
                    result = call(*args, **kwargs)
                    return list(result) if listing else result
                finally:
                    print(
                        json.dumps(
                            {
                                "step": name,
                                "pattern": args[0] if listing and args else kwargs.get("match", ""),
                                "seconds": time.perf_counter() - started,
                                "record_requests": requested - before,
                                "foreign_records_read": len(foreign_reads) - read_before,
                            }
                        )
                    )

            monkeypatch.setattr(place, name, observed)

        monkeypatch.setattr(records, "notes", observed_notes)
        monkeypatch.setattr(records, "_by_name", observed_requests)
        measured(redis, "scan_iter", listing=True)
        measured(redis, "key_names", listing=True)
        measured(fencing, "write")
        measured(restore_parts._Lease, "drop")
        measured(exits, "forget_swarm")
        measured(store.names, "release")
        started = time.perf_counter()
        store.remove("sw")
        print(
            json.dumps(
                {
                    "step": "remove",
                    "seconds": time.perf_counter() - started,
                    "record_requests": requested,
                    "foreign_records_read": len(foreign_reads),
                }
            )
        )
        assert foreign_reads == []
        assert store.slugs() == []
        assert all(redis.get(key) == value for key, value in foreign.items())
        assert all(redis.get(key) is None for key in own)


@pytest.mark.feature("swarm-remove-reads-own-keys")
def test_removal_interrupted_after_a_delete_batch_finishes_on_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    from tests.store_double import StoreDouble

    redis = StoreDouble()
    store = RedisStore(redis)
    store.create(SwarmConfig("sw", "/repo", 1, 0))
    store.create(SwarmConfig("swx", "/repo", 1, 0))
    own = {ledger_workspace.task_files_key("h1", "sw", f"t{number}"): "own" for number in range(7)}
    foreign = ledger_workspace.task_files_key("h1", "swx", "t1")
    redis.mset({**own, foreign: "foreign"})
    monkeypatch.setattr(restore_parts, "KEYS_AT_ONCE", 2)
    drop = restore_parts._Lease.drop

    def interrupted(lease: Any, *keys: str, unlist: str = "") -> None:
        drop(lease, *keys, unlist=unlist)
        if keys and not unlist:
            raise ConnectionError("interrupted removal after a deletion batch")

    with monkeypatch.context() as patch:
        patch.setattr(restore_parts._Lease, "drop", interrupted)
        with pytest.raises(ConnectionError, match="after a deletion batch"):
            store.remove("sw")
    assert store.config("sw").state == "stopped"
    assert "sw" in store.slugs()
    store.remove("sw")
    assert store.slugs() == ["swx"]
    assert list(redis.scan_iter(match=store.key("sw", "*"))) == []
    assert all(redis.get(key) is None for key in own)
    assert redis.get(foreign) == "foreign"


@pytest.mark.feature("swarm-remove-reads-own-keys")
def test_fresh_removal_check_is_registered_and_passes() -> None:
    from scripts.swarm import fresh_proof

    assert fresh_proof.CHECKS["swarm-remove-own-records"]()


@pytest.mark.feature("swarm-remove-reads-own-keys")
def test_fresh_removal_check_rejects_record_scans(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.feature_checks import swarm_remove_own_records
    from scripts.inbox.record_store import RecordStore

    monkeypatch.setattr(RecordStore, "key_names", lambda self, pattern: self.scan(pattern))
    assert not swarm_remove_own_records.held()


@pytest.mark.feature("swarm-remove-reads-own-keys")
def test_fresh_removal_check_rejects_leftover_keys_on_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.feature_checks import swarm_remove_own_records

    drop = restore_parts._Lease.drop

    def left_behind(lease: Any, *keys: str, unlist: str = "") -> None:
        drop(lease, unlist=unlist)

    monkeypatch.setattr(restore_parts._Lease, "drop", left_behind)
    assert not swarm_remove_own_records.held()
