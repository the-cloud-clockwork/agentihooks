"""Live check that the master loop duties message counts what a master cannot act on, asked of the installed code over a
made up ledger with many done focus records and red gate tasks."""

LINES = 40


def short() -> bool:
    """Whether a first message stays under forty lines with every unowned urgent task named and the done focus records
    and red gate tasks counted, and the next one leads with the one new task and counts the others."""
    from scripts.swarm import master_loop as loop

    names = [f"t{number}" for number in range(100)]
    done = tuple(loop.Focus(f"tasks/{name}", ((name, "done"),)) for name in names)
    gates = tuple(loop.Urgent(f"promo-{number}-0", "open", "") for number in range(100))
    waiting = tuple(loop.Urgent(name, "open", "") for name in names)
    first = loop.Digest(done, (*gates, *waiting), (), (), (loop.Gone("t0", "url", ""),))
    second = loop.Digest(done, (*first.urgent, loop.Urgent("t100", "open", "")), (), (), first.gone)
    opening = loop.text("probe", first)
    following = loop.text("probe", second, loop.told(first)).splitlines()
    return (
        len(opening.splitlines()) < LINES
        and all(f"{name} open, owner none" in opening for name in names)
        and "tasks/t1" not in opening
        and "promo-" not in opening
        and following[3] == "- t100 open, owner none"
        and following[5:]
        == [
            "- Tasks of red dev gates: 100, the newest gate 99",
            f"- {loop.SECTIONS[1]}: 100",
            f"- {loop.SECTIONS[4]}: t0 url, owner none",
            "- Focus records whose tasks are all done: 100",
        ]
    )
