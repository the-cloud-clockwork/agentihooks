from scripts.handoff import transfers
from scripts.swarm import launch_check, preempt, tick


class OnlyTransferReleases:
    def _claim(self, slug: str, name: str, row: dict, record: object, timer: object) -> dict | None:
        # ok: admission-step-skips-release
        self.store.claim(slug, row["id"], name)
        live = self._mark(slug, {}, row, name)
        # ok: admission-step-skips-release
        timer.mark("ledger")
        if live is None:
            return None
        # ruleid: admission-step-skips-release
        row["seeds"] = self._seeds(slug, row, {}, name)
        # ruleid: admission-step-skips-release
        task = tick.primed(self.store, slug, record.seat, row)
        try:
            # ok: admission-step-skips-release
            task["transfer"] = transfers.attach(self.store, slug, record)
        except Exception:
            # ok: admission-step-skips-release
            self._release(slug, row["id"], name)
            raise
        # ruleid: admission-step-skips-release
        launch_check.begin(self.store, slug, record, 0)
        # ruleid: admission-step-skips-release
        preempt.attempted(self.store, slug, row["id"], 0)
        return task


class HandlerKeepsTheClaim:
    def _claim(self, slug: str, name: str, row: dict) -> dict | None:
        live = self._mark(slug, {}, row, name)
        if live is None:
            return None
        try:
            # ruleid: admission-step-skips-release
            live["seeds"] = self._seeds(slug, row, {}, name)
        except Exception:
            live["seeds"] = {}
            raise
        return live


class EveryStepReleases:
    def _claim(self, slug: str, name: str, row: dict, record: object, timer: object) -> dict | None:
        live = self._mark(slug, {}, row, name)
        # ok: admission-step-skips-release
        timer.mark("ledger")
        if live is None:
            return None
        try:
            # ok: admission-step-skips-release
            row["seeds"] = self._seeds(slug, row, {}, name)
            # ok: admission-step-skips-release
            task = tick.primed(self.store, slug, record.seat, row)
            # ok: admission-step-skips-release
            launch_check.begin(self.store, slug, record, 0)
        except Exception:
            # ok: admission-step-skips-release
            self._release(slug, row["id"], name)
            self.store.redis.delete(slug)
            raise
        return task
