def _health_findings(cli: object, get: object) -> None:
    # ruleid: feature-health-findings-worker
    value = findings(store, slug, config, tasks, events, view)
    # ruleid: feature-health-findings-worker
    box["found"] = value


def _health_findings(cli: object, get: object) -> None:
    # ruleid: feature-health-findings-worker
    value = health_compute.compute(snapshot)
    if _health_current(get, deadline, doc, view, current, box):
        # ok: feature-health-findings-worker
        box["found"] = value


def _health_findings(cli: object, get: object) -> None:
    # ok: feature-health-findings-worker
    value = cpu_worker.WORKER.run(cpu_worker.HEALTH, snapshot, deadline).value
    if _health_current(get, deadline, doc, view, current, box):
        # ok: feature-health-findings-worker
        box["found"] = value


def compute(snapshot: object) -> object:
    # ruleid: feature-health-findings-worker
    store.redis.get("state")
    # ruleid: feature-health-findings-worker
    placement_waits.prune(store, slug, tasks, at)
    # ruleid: feature-health-findings-worker
    checks.cached(client, prefix)
    # ruleid: feature-health-findings-worker
    verdicts.visible(found, at, cooldown)
    # ruleid: feature-health-findings-worker
    os.getenv("HEALTH_LIMIT")
    # ruleid: feature-health-findings-worker
    get_redis()


def compute(snapshot: object) -> object:
    # ok: feature-health-findings-worker
    return finding_rows.attach(health.findings(snapshot), events, tasks, rows)


def gather_findings(store: object) -> object:
    # ruleid: feature-health-findings-worker
    return Gathered(snapshot, agents)


def gather_findings(store: object) -> object:
    # ok: feature-health-findings-worker
    return Gathered(health_compute.compact(snapshot), agents)


def _status_publish(cli, get):
    found = get("box").get("found")
    # ruleid: feature-health-findings-worker
    if found is None and get("failure") is None:
        found = commands.published_findings(get("store"), get("slug"))
    cli._publish_tick_status(found)


def _status_publish(cli, get):
    found, failure = get("box").get("found"), get("failure")
    # ok: feature-health-findings-worker
    if found is None and (failure is None or isinstance(failure, cpu_worker.WorkerError)):
        found = commands.published_findings(get("store"), get("slug"))
    # ruleid: feature-health-findings-worker
    if found is None and isinstance(failure, cpu_worker.WorkerError):
        found = []
    cli._publish_tick_status(found)


def _status_publish(cli, get):
    found, failure = get("box").get("found"), get("failure")
    attempted = get("box").get("health attempted") or isinstance(failure, cpu_worker.WorkerError)
    # ok: feature-health-findings-worker
    if found is None and (failure is None or attempted):
        found = commands.published_findings(get("store"), get("slug"))
    if found is None and attempted:
        found = []
    cli._publish_tick_status(found)


def run_tick():
    # ruleid: feature-health-findings-worker
    published: dict[str, Any] = PassBox()


def run_tick():
    # ok: feature-health-findings-worker
    published: dict[str, Any] = PassBox({"health attempted": box.get("health attempted")})


def run_tick():
    # ok: feature-health-findings-worker
    doc, view, beating, box, ended = {}, None, ExitStack(), PassBox(), None
