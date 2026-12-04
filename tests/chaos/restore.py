"""Restore and reconcile drill beside the chaos drill.

Runs the chaos fleet under load with the hub reconciler, pauses the fleet, captures its JetStream set with the swarm
backup's JetStream part, stops NATS, wipes its storage, restores and verifies the set into the empty server, resumes
the fleet, requests a hub reconcile and waits for its pass, keeps offering for a window, drains and audits the merged
journals for zero lost and zero duplicated work.
"""

import argparse
import json
import shutil
import signal
import sys
import time
from pathlib import Path

from nats.js.errors import APIError

from hooks.memory import archive
from scripts.events.envelope import Envelope
from scripts.events.subjects import subject
from scripts.hub import reconciler
from scripts.swarm_v2 import backup_jetstream
from tests.chaos import audit
from tests.chaos.journal import now_ms, read
from tests.chaos.run import HUBS, Chaos, last_kind


class Restore(Chaos):
    def __init__(self, args: argparse.Namespace, folder: Path) -> None:
        super().__init__(args, folder)
        self.archive = archive.ObjectStore(folder / "archive")
        self.target = backup_jetstream.Server(self.server.url)
        self.failure = ""

    def _failed(self, error: Exception) -> None:
        text = f"{type(error).__name__}: {error}"[:300]
        if text != self.failure:
            self.failure = text
            self.journal.write("bus-error", error=text)

    def _offer(self) -> None:
        try:
            super()._offer()
        except Exception as error:
            self._failed(error)
            raise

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
        except Exception as error:
            self._failed(error)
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
    found = Restore(args, folder).run()
    (folder / "report.json").write_text(json.dumps(found, indent=2, default=str))
    print(summary(found))
    return 0 if found["contract_met"] else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
