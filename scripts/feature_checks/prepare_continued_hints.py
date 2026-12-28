from scripts.feature_checks import landed_branch_leaves, prepare_landed_work


def judged() -> bool:
    with landed_branch_leaves.published() as (_, work):
        return all(
            prepare_landed_work._start(work, "open", source=source) == "origin/open"
            for source in ("handoff_envelope", "reclaim")
        )
