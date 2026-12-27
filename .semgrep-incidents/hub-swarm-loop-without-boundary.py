from typing import Any

from scripts.swarm import readiness


class Unguarded:
    def poll(self) -> None:
        self: Any
        for slug in self._source.slugs():
            # ruleid: hub-swarm-loop-without-boundary
            view = self._source.snapshot(slug)
            # ruleid: hub-swarm-loop-without-boundary
            readiness.publish(self._bus, view, self._clock())


class SnapshotOutside:
    def poll(self) -> None:
        self: Any
        for slug in self._source.slugs():
            # ruleid: hub-swarm-loop-without-boundary
            view = self._source.snapshot(slug)
            try:
                # ok: hub-swarm-loop-without-boundary
                readiness.publish(self._bus, view, self._clock())
            except Exception as exc:
                print(f"{slug} skipped: {exc}")
                continue


class OneBoundaryForAll:
    def poll(self) -> None:
        self: Any
        try:
            for slug in self._source.slugs():
                # ruleid: hub-swarm-loop-without-boundary
                view = self._source.snapshot(slug)
                # ruleid: hub-swarm-loop-without-boundary
                readiness.publish(self._bus, view, self._clock())
        except Exception as exc:
            print(f"pass ended: {exc}")


class Guarded:
    def poll(self) -> None:
        self: Any
        for slug in self._source.slugs():
            try:
                # ok: hub-swarm-loop-without-boundary
                view = self._source.snapshot(slug)
                # ok: hub-swarm-loop-without-boundary
                placed = readiness.publish(self._bus, view, self._clock())
            except Exception as exc:
                print(f"{slug} skipped: {exc}")
                continue
            print(f"{slug} placed={len(placed)}")
