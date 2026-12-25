class Red:
    # ruleid: run-wait-declaration-walks-finished-runs
    def learn_suite(held):
        repo, number = RUN_URL.findall(held["target"])[0]
        _keep_suite(held, _run(repo, number, "wait.declared"))


class Cached:
    # ruleid: run-wait-declaration-walks-finished-runs
    def learn_suite(held):
        runs_resolution(held)


class Clean:
    # ok: run-wait-declaration-walks-finished-runs
    def learn_suite(held):
        """Move past the finished runs."""
        forget(*targets(held))
        runs_resolution(held, "wait.declared")
