from typing import Any

from scripts.swarm import readiness


def unguarded(bus: Any, source: Any, now: int) -> None:
    for slug in source.slugs():
        # ruleid: hub-swarm-loop-without-boundary
        view = source.snapshot(slug)
        # ruleid: hub-swarm-loop-without-boundary
        readiness.publish(bus, view, now)


def snapshot_outside(bus: Any, source: Any, now: int) -> None:
    for slug in source.slugs():
        # ruleid: hub-swarm-loop-without-boundary
        view = source.snapshot(slug)
        try:
            # ok: hub-swarm-loop-without-boundary
            readiness.publish(bus, view, now)
        except Exception as exc:
            print(f"{slug} skipped: {exc}")
            continue


def one_boundary_for_all(bus: Any, source: Any, now: int) -> None:
    try:
        for slug in source.slugs():
            # ruleid: hub-swarm-loop-without-boundary
            view = source.snapshot(slug)
            # ruleid: hub-swarm-loop-without-boundary
            readiness.publish(bus, view, now)
    except Exception as exc:
        print(f"pass ended: {exc}")


def guarded(bus: Any, source: Any, now: int) -> None:
    for slug in source.slugs():
        try:
            # ok: hub-swarm-loop-without-boundary
            view = source.snapshot(slug)
            # ok: hub-swarm-loop-without-boundary
            placed = readiness.publish(bus, view, now)
        except Exception as exc:
            print(f"{slug} skipped: {exc}")
            continue
        print(f"{slug} placed={len(placed)}")
