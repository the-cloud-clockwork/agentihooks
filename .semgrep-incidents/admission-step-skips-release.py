from scripts.handoff import transfers
from scripts.swarm import launch_check, tick


class OnlyTransferReleases:
    def _claim(self, slug: str, name: str, row: dict, record: object) -> dict:
        # ruleid: admission-step-skips-release
        row["seeds"] = self._seeds(slug, row, {}, name)
        # ruleid: admission-step-skips-release
        task = tick.primed(self.store, slug, record.seat, row)
        try:
            # ok: admission-step-skips-release
            task["transfer"] = transfers.attach(self.store, slug, record)
        except Exception:
            self._release(slug, row["id"], name)
            raise
        # ruleid: admission-step-skips-release
        launch_check.begin(self.store, slug, record, 0)
        return task


class HandlerKeepsTheClaim:
    def _claim(self, slug: str, name: str, row: dict, record: object) -> dict:
        try:
            # ruleid: admission-step-skips-release
            row["seeds"] = self._seeds(slug, row, {}, name)
        except Exception:
            print(f"no seeds for {name}")
            raise
        return row


class EveryStepReleases:
    def _claim(self, slug: str, name: str, row: dict, record: object) -> dict:
        try:
            # ok: admission-step-skips-release
            row["seeds"] = self._seeds(slug, row, {}, name)
            # ok: admission-step-skips-release
            task = tick.primed(self.store, slug, record.seat, row)
            # ok: admission-step-skips-release
            launch_check.begin(self.store, slug, record, 0)
        except Exception:
            self._release(slug, row["id"], name)
            raise
        return task
