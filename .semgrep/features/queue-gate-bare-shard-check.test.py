# ruleid: feature-queue-gate-bare-checker-admission
def inventory(jobs: list[dict[str, str]]) -> None:
    for job in jobs:
        name = job["name"]
        if name != "shard-check (3.12)":
            raise ValueError(name)


# ruleid: feature-queue-gate-bare-checker-admission
def inventory(jobs: list[dict[str, str]]) -> None:
    for job in jobs:
        name = job["name"]
        if name != "shard-check (3.12)":
            if (name, job["status"]) != ("shard-check", "completed"):
                raise ValueError(name)


# ok: feature-queue-gate-bare-checker-admission
def inventory(jobs: list[dict[str, str]]) -> None:
    for job in jobs:
        name = job["name"]
        if name != "shard-check (3.12)":
            if (name, job["status"], job.get("conclusion")) != ("shard-check", "completed", "skipped"):
                raise ValueError(name)


# ruleid: feature-queue-gate-original-diagnostic-first
def verify(groups: dict, expected: set, lost: object) -> bool:
    finished = [checked(groups.get(name), "success") for name in REQUIRED]
    recovered, originals_finished = originals(groups, expected, lost)
    return all(finished) and originals_finished


# ok: feature-queue-gate-original-diagnostic-first
def verify(groups: dict, expected: set, lost: object) -> bool:
    recovered, originals_finished = originals(groups, expected, lost)
    finished = [checked(groups.get(name), "success") for name in REQUIRED]
    return all(finished) and originals_finished
