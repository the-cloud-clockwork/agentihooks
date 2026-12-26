from scripts.swarm import done_gate, fixer_pin


def closes_every_fixer(ledger, slug, tasks):
    for task in tasks:
        # ruleid: promotion-fixer-closes-pinned
        ledger.update_task(slug, task["id"], dict(done_gate.DONE), by="swarm", if_state=("open",))


def closes_with_its_own_fields(ledger, slug, task):
    # ruleid: promotion-fixer-closes-pinned
    ledger.update_task(slug, task["id"], {"state": "done", "awaiting": ""}, by="swarm")


def asks_and_closes_anyway(ledger, slug, tasks, pins):
    for task in tasks:
        verdict = pins.judge(task)
        if not verdict.closes:
            print(verdict.text)
        # ruleid: promotion-fixer-closes-pinned
        ledger.update_task(slug, task["id"], dict(done_gate.DONE), by="swarm")


def closes_only_the_pinned(ledger, slug, tasks, pins):
    for task in tasks:
        verdict = pins.judge(task)
        if not verdict.closes:
            print(verdict.text)
            continue
        # ok: promotion-fixer-closes-pinned
        ledger.update_task(slug, task["id"], dict(done_gate.DONE), by="swarm")


def closes_another_after_the_check(ledger, slug, tasks, pins, other):
    for task in tasks:
        verdict = pins.judge(task)
        if not verdict.closes:
            continue
        # ruleid: promotion-fixer-closes-pinned
        ledger.update_task(slug, other["id"], dict(done_gate.DONE), by="swarm")


def closes_by_a_bare_id(ledger, slug, task_id):
    # ruleid: promotion-fixer-closes-pinned
    ledger.update_task(slug, task_id, dict(done_gate.DONE), by="swarm")


def closes_a_batch_of_the_pinned(ledger, slug, tasks, pins):
    texts: dict[str, str] = {}
    for task in tasks:
        if len(texts) >= 50:
            continue
        verdict = pins.judge(task)
        if not verdict.closes:
            print(verdict.text)
            continue
        # ok: promotion-batch-closes-pinned
        texts[task["id"]] = "passed"
    # ok: promotion-batch-closes-pinned
    return ledger.finish_tasks(slug, texts, dict(done_gate.DONE), "swarm", ("open",))


def closes_a_batch_of_every_fixer(ledger, slug, tasks):
    texts: dict[str, str] = {}
    for task in tasks:
        # ruleid: promotion-batch-closes-pinned
        texts[task["id"]] = "passed"
    closed = ledger.finish_tasks(slug, texts, dict(done_gate.DONE), "swarm", ("open",))
    return closed


def adds_unjudged_fixers_beside_the_judged(ledger, slug, tasks, pins, others, name):
    texts: dict[str, str] = {}
    for task in tasks:
        verdict = pins.judge(task)
        if not verdict.closes:
            continue
        # ok: promotion-batch-closes-pinned
        texts[task["id"]] = "passed"
        # ruleid: promotion-batch-closes-pinned
        texts[name] = "passed"
    for other in others:
        # ruleid: promotion-batch-closes-pinned
        texts[other["id"]] = "passed"
    # ruleid: promotion-batch-closes-pinned
    texts.update(others)
    ledger.finish_tasks(slug, texts, dict(done_gate.DONE), "swarm", ("open",))


def closes_a_given_batch(ledger, slug, tasks):
    # ruleid: promotion-batch-closes-pinned
    ledger.finish_tasks(slug, {task["id"]: "passed" for task in tasks}, dict(done_gate.DONE), "swarm", ("open",))


def files_without_the_contract(ledger, slug):
    # ruleid: promotion-fixer-carries-contract
    fields = {"task": "promo-1-0", "lane": "ci", "kind": "ci", "rank": "urgent"}
    ledger.add_task(slug, fields, "swarm")


def files_with_the_contract(ledger, slug):
    # ok: promotion-fixer-carries-contract
    fields = {"task": "promo-1-0", "kind": "ci", "contract": dict(fixer_pin.CONTRACT)}
    ledger.add_task(slug, fields, "swarm")
