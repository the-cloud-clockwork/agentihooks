from collections.abc import Iterator


class MissingRun:
    def tick_github(self) -> Iterator[str]:
        # ruleid: tick-github-fakes-cached-run
        for name in ("rest", "snapshot", "conditional_pages", "job_log"):
            yield name


class Complete:
    def tick_github(self) -> Iterator[str]:
        # ok: tick-github-fakes-cached-run
        for name in ("rest", "snapshot", "conditional_pages", "job_log", "run"):
            yield name
