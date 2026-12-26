"""Live check of the installed stand in record: a whole stand in of a made up swarm over a store in memory. It reads and
writes nothing of a real swarm."""

from typing import Any, cast

SLUG = "probe"
NOW_MS = 1_800_000_000_000


def acting() -> list[list[str]]:
    """The seats that act before a stand in, after its open, after it passed on, while its duties return and after its
    close; a write at an old epoch is tried before each one that counts."""
    from scripts.swarm import fresh_proof
    from scripts.swarm_v2 import stand_in

    lab = cast(Any, fresh_proof)
    redis = lab._lab_client(lab._LabRecords())
    second, third = (stand_in.Candidate(f"master-{number}@{SLUG}", f"hive-{number}") for number in (2, 3))

    def seats() -> list[str]:
        known = (f"master@{SLUG}", second.seat, third.seat)
        return [seat for seat in known if stand_in.acts(redis, SLUG, seat)]

    seen = [seats()]
    stand_in.open_record(redis, SLUG, 0, second, "home", "a play", NOW_MS)
    stand_in.open_record(redis, SLUG, 0, third, "home", "a play", NOW_MS)
    seen.append(seats())
    stand_in.pass_on(redis, SLUG, 0, second, NOW_MS)
    stand_in.pass_on(redis, SLUG, 1, third, NOW_MS)
    seen.append(seats())
    stand_in.close_record(redis, SLUG, 1, NOW_MS)
    stand_in.mark_returning(redis, SLUG, 2)
    seen.append(seats())
    stand_in.close_record(redis, SLUG, 3, NOW_MS)
    seen.append(seats())
    return seen


def one_acts() -> bool:
    """Whether the front door, the stand in, its successor and the front door again act in turn, each alone."""
    turns = ("master", "master-2", "master-3", "master-3", "master")
    return acting() == [[f"{seat}@{SLUG}"] for seat in turns]


def main() -> int:
    if one_acts():
        print("one master seat acts as front door at every step of a stand in")
        return 0
    print(f"FAIL: the seats that acted at each step were {acting()}")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
