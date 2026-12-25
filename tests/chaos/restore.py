"""Restore and reconcile drill beside the chaos drill.

Runs the chaos fleet under load with the hub reconciler, pauses the fleet, captures its JetStream set with the swarm
backup's JetStream part, stops NATS, wipes its storage, restores and verifies the set into the empty server, resumes
the fleet, requests a hub reconcile and waits for its pass, keeps offering for a window, drains and audits the merged
journals for zero lost and zero duplicated work.

With --records it loads a kept set of the swarm's record streams into the empty server instead of capturing its own,
with the script the hourly production backup runs, and starts the fleet once the set is in and compared.
"""

import argparse
import asyncio
import importlib.util
import json
import os
import shutil
import signal
import sys
import time
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType
from typing import Any
from unittest.mock import patch

from nats.errors import Error as NatsError
from nats.js.errors import APIError

from hooks.memory import archive
from scripts.events.config import BACKEND_ENV, CREDENTIALS_ENV, URL_ENV
from scripts.events.envelope import Envelope
from scripts.events.subjects import subject
from scripts.hub import reconciler
from scripts.swarm_v2 import backup_jetstream
from scripts.swarm_v2.backup import FAILED, PARTIAL, VERIFIED
from tests.chaos import audit
from tests.chaos.journal import now_ms, read
from tests.chaos.run import HUBS, Chaos, last_kind

KINDS = {"k": "keys", "p": "parts"}
EXPIRY_LAG_S = 5


class Restore(Chaos):
    def __init__(self, args: argparse.Namespace, folder: Path) -> None:
        super().__init__(args, folder)
        self.archive = archive.ObjectStore(folder / "archive")
        self.target = backup_jetstream.Server(self.server.url)

    def before_fleet(self) -> None:
        """What the drill does to the empty server before its fleet starts."""

    def _signal(self, sent: signal.Signals) -> None:
        for proc in self.fleet.procs.values():
            if proc.poll() is None:
                proc.send_signal(sent)

    def restore_bus(self) -> None:
        hives = [name for name in self.fleet.procs if name.startswith("hive-")]
        self.run_for(15, lambda: any(last_kind(self.folder / f"{name}.jsonl") == "launching" for name in hives))
        self._signal(signal.SIGSTOP)
        try:
            time.sleep(self.args.settle_s)
            at = now_ms()
            set_id = backup_jetstream.capture(self.target, self.archive, at / 1000)
            self.journal.write("captured", set_id=set_id, at=at)
            self.server.kill()
            self._drop_bus()
            shutil.rmtree(self.server.store)
            self.journal.write("wiped")
            self.server.start()
            self._restore(set_id)
        finally:
            self._signal(signal.SIGCONT)

    def _restore(self, set_id: str) -> None:
        try:
            streams = backup_jetstream.restore(self.archive, set_id, self.target)
            self.journal.write("restored", streams=len(streams))
        except (archive.EvidenceIntegrityError, backup_jetstream.Shifted, APIError) as error:
            self.journal.write("restored", streams=0, error=type(error).__name__)
        found = backup_jetstream.verify(self.archive, set_id, self.target)
        self.journal.write("verified", status=found["status"], lost=found["lost"])

    def _reconciled(self, requested: int) -> bool:
        try:
            entry = self._bus().state(reconciler.BUCKET).get(reconciler.COMPLETED)
        except Exception:
            self._drop_bus()
            return False
        return entry is not None and int(entry.value) >= requested

    def reconcile(self) -> None:
        requested = now_ms()
        swarm = self.args.swarm
        event = Envelope(
            id=f"reconcile:{swarm}:{requested}",
            type="reconcile.requested",
            swarm=swarm,
            entity="swarm",
            key=swarm,
            version=1,
            time=requested,
            author="chaos",
            data={},
        )
        self._bus().for_swarm(swarm).events.publish(subject(swarm, "reconcile", "requested"), event)
        self.journal.write("reconcile-requested")
        if self.run_for(self.args.reconcile_s, lambda: self._reconciled(requested)):
            self.journal.write("reconciled")

    def run(self) -> dict:
        try:
            self.server.start()
            self.before_fleet()
            for name in HUBS:
                self.fleet.spawn(name, "tests.chaos.hub", "--name", name, "--reconcile")
            for index in range(1, self.args.hives + 1):
                hive = f"hive-{index}"
                self.fleet.spawn(hive, "tests.chaos.hive", "--hive", hive, "--capacity", str(self.args.capacity))
            self.run_for(self.args.warmup_s)
            self.restore_bus()
            self.reconcile()
            self.run_for(self.args.window_s)
            self.drain()
        finally:
            self.fleet.stop()
            self.server.stop()
        return audit.restore_report(read(self.folder))


def records_script(path: Path) -> ModuleType:
    """Import the script of the hourly production backup from its file."""
    spec = importlib.util.spec_from_file_location("drill_records", path)
    if spec is None or spec.loader is None:
        raise ValueError(f"{path} is not a python file")
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    return script


class LoadedRestore(Restore):
    """The drill on a kept set of the record streams: its counts are the manifest the restored streams must equal."""

    def __init__(self, args: argparse.Namespace, folder: Path) -> None:
        super().__init__(args, folder)
        self.script = records_script(Path(args.records))
        self.counts: dict[str, dict[str, int]] = {}

    def before_fleet(self) -> None:
        path = self.script.chosen(self.args.records_set)
        taken = datetime.strptime(self.script.NAME.fullmatch(path.name)[1], "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC)
        self.journal.write("captured", set_id=path.name, at=int(taken.timestamp() * 1000))
        self.journal.write("wiped")
        with patch.dict(os.environ, {BACKEND_ENV: "nats", URL_ENV: self.server.url}):
            os.environ.pop(CREDENTIALS_ENV, None)
            try:
                asyncio.run(self._load(path))
            except (self.script.Failed, NatsError, TimeoutError) as error:
                self.journal.write("restored", streams=0, error=str(error) or type(error).__name__)
                self.journal.write("verified", status=FAILED, lost={})
                return
            lost = asyncio.run(self._compared(path))
        status = VERIFIED if not lost else PARTIAL if len(lost) < len(self.counts) else FAILED
        self.journal.write("verified", status=status, lost=lost)

    def restore_bus(self) -> None:
        """The set is in before the fleet starts, so nothing is captured or wiped under load."""

    async def _load(self, path: Path) -> None:
        """Make the streams of the set with one copy, as one server holds no more, and load every record."""
        configs = self.script.streams_of(path)
        nc = await self.script.connect()
        try:
            for bucket, config in configs.items():
                own = {name: value for name, value in (config.get("metadata") or {}).items() if name[:6] != "_nats."}
                asked = {**config, "num_replicas": 1, "metadata": own}
                made = await self.script.ask(nc, f"STREAM.CREATE.KV_{bucket}", asked)
                if error := made.get("error"):
                    raise self.script.Failed(f"{bucket}: {error.get('description')}")
        finally:
            await nc.close()
        await self.script.load(path)
        self.journal.write("restored", streams=len(configs))

    async def _compared(self, path: Path) -> dict[str, list[str]]:
        """Compare the keys and parts of each stream with the set, less the records whose own end passed."""
        began = time.time()
        found: Counter[str] = Counter()
        nc = await self.script.connect()
        try:
            for bucket in self.script.streams_of(path):
                for kind in KINDS:
                    asked = {"subjects_filter": f"$KV.{bucket}.{kind}.>"}
                    answer = await self.script.ask(nc, f"STREAM.INFO.KV_{bucket}", asked)
                    found[f"{bucket}.{kind}"] = answer.get("total", 0)
        finally:
            await nc.close()
        ended = time.time()
        held, over, ending = Counter[str](), Counter[str](), Counter[str]()
        for head, _ in self.script.held(path):
            _, bucket, kind, *_ = head["s"].split(".")
            left = self.script.life_left(head)
            name, end = f"{bucket}.{kind}", None if left is None else time.time() + left
            held[name] += 1
            over[name] += end is not None and end < began - EXPIRY_LAG_S
            ending[name] += end is not None and began - EXPIRY_LAG_S <= end <= ended + EXPIRY_LAG_S
        lost: dict[str, list[str]] = {}
        for name, restored in found.items():
            bucket, kind = name.rsplit(".", 1)
            due, named = held[name] - over[name], KINDS[kind]
            self.counts.setdefault(bucket, {}).update(
                {named: held[name], f"{named}_expired": over[name], f"{named}_restored": restored}
            )
            if not due - ending[name] <= restored <= due:
                lost.setdefault(bucket, []).append(named)
        return lost

    def run(self) -> dict[str, Any]:
        return {**super().run(), "records": self.counts}


def summary(found: dict) -> str:
    restore, final = found["restore"], found["final"]
    return "\n".join(
        [
            f"restore: {restore['status']} over {restore['streams']} streams, error {restore['restore_error']}, lost "
            f"streams {json.dumps(restore['lost_streams'])}, restore {restore['restore_s']} s, capture age "
            f"{restore['capture_age_s']} s, reconciler pass observed {restore['reconcile_s']} s after the request",
            f"final: offered {final['offered']}, launches {final['launches']}, duplicate claims "
            f"{final['duplicate_claims']}, reruns {final['reruns']}, orphans {final['orphans']} "
            f"{json.dumps(final['orphaned'])}, exit events handled twice {final['exit_events_handled_twice']}, "
            f"never handled {final['exit_events_never_handled']}",
            f"contract met: {found['contract_met']}",
        ]
    )


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="chaos restore")
    parser.add_argument("--folder", required=True)
    parser.add_argument("--swarm", default="chaos")
    parser.add_argument("--nats-server")
    parser.add_argument("--records", help="the records.py of the production backup; loads a kept set of RECORDS_FOLDER")
    parser.add_argument("--records-set", default="", help="the set to load, by default the newest that holds the keys")
    parser.add_argument("--hives", type=int, default=3)
    parser.add_argument("--capacity", type=int, default=4)
    parser.add_argument("--offer-s", type=float, default=1.5)
    parser.add_argument("--warmup-s", type=float, default=20)
    parser.add_argument("--settle-s", type=float, default=1)
    parser.add_argument("--reconcile-s", type=float, default=reconciler.INTERVAL_MS / 1000 + 30)
    parser.add_argument("--window-s", type=float, default=60)
    parser.add_argument("--drain-s", type=float, default=120)
    args = parser.parse_args(argv)
    folder = Path(args.folder)
    folder.mkdir(parents=True, exist_ok=False)
    found = (LoadedRestore if args.records else Restore)(args, folder).run()
    (folder / "report.json").write_text(json.dumps(found, indent=2, default=str))
    print(summary(found))
    for bucket, counts in found.get("records", {}).items():
        print(f"{bucket}: {json.dumps(counts)}")
    return 0 if found["contract_met"] else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
