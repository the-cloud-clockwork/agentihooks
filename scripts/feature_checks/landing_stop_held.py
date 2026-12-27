"""Live check of the installed stop of landings over a store in memory: it holds an agent that started after it, lets an
exempt one through and ends by itself. It reads and writes nothing of a real swarm."""

from typing import Any, cast

NOW_MS = 1_800_000_000_000
LASTS_MS = 300_000


def seen() -> list[bool]:
    """Whether a landing is held before a stop, while it runs, for an exempt task, in a repository it does not name and
    at its end."""
    from scripts.swarm import fresh_proof, landing_stop, panic

    lab = cast(Any, fresh_proof)
    redis = lab._lab_client(lab._LabRecords())
    repository = panic.REPOS[0]

    def held(caller: str, now: int, named: str = repository) -> bool:
        return landing_stop.STOPPED in landing_stop.refusal(landing_stop.current(redis, now), named, (caller,))

    before = held("late", NOW_MS)
    landing_stop.start(redis, landing_stop.Stop((repository,), NOW_MS, NOW_MS + LASTS_MS, "a play", "probe", ("fix",)))
    last = NOW_MS + LASTS_MS - 1
    return [before, held("late", last), held("fix", last), held("late", last, "o/r"), held("late", last + 1)]


def holds_and_ends() -> bool:
    return seen() == [False, True, False, False, False]


def main() -> int:
    if holds_and_ends():
        print("a stop of landings holds a later agent, spares an exempt one and ends by itself")
        return 0
    print(f"FAIL: held before, during, exempt, elsewhere and after was {seen()}")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
