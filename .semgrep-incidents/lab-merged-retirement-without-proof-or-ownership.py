# ruleid: lab-merged-retirement-without-proof-or-ownership
def select(engine: object) -> None:
    for repo in repositories:
        for run, origin in groups.items():
            if engine._dev_reaches(repo, origin["head"]):
                continue


# ruleid: lab-merged-retirement-without-proof-or-ownership
def select(engine: object) -> None:
    for repo in repositories:
        try:
            for run, origin in groups.items():
                replacement = _replaced(engine, repo, origin["head"], proofs)
                state = engine.grade(run)
                if state is not None:
                    candidates.append(Retirement(run, repo, state.head, state.lane, [], replacement))
        except Error:
            continue


# ok: lab-merged-retirement-without-proof-or-ownership
def select(engine: object) -> None:
    for repo in repositories:
        try:
            for run, origin in groups.items():
                replacement = _replaced(engine, repo, origin["head"], proofs)
                state = engine.grade(run) if replacement else None
                if state is not None:
                    candidates.append(Retirement(run, repo, state.head, state.lane, [], replacement))
        except Error:
            continue


# ruleid: lab-merged-retirement-without-proof-or-ownership
def replay(engine: object) -> None:
    for run, item in journal.items():
        exclusive = sorted(set(item.jobs))
        dropped = rerun_rows.dropped(engine.queue, engine.objects, item.head, lambda _: engine.queue.retire(exclusive))


# ok: lab-merged-retirement-without-proof-or-ownership
def replay(engine: object) -> None:
    for run, item in journal.items():
        exclusive = sorted(set(item.jobs) - owners)
        dropped = rerun_rows.dropped(engine.queue, engine.objects, item.head, lambda _: engine.queue.retire(exclusive))
