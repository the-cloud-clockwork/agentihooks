# ruleid: feature-direct-queue-waits-held-turn
def cmd_merge(store, args):
    if args.action == "queue":
        with merge_queue.queue_admission.using(store.config(args.slug).merge_groups):
            result = merge_queue.operate(args.action, args.url)
        ready.queue_hold(store, args.slug, agent, args.url, result, LedgerClient, now_ms)
    print(json.dumps(result))


# ok: feature-direct-queue-waits-held-turn
def cmd_merge(store, args):
    if args.action == "queue":
        with merge_queue.queue_admission.using(store.config(args.slug).merge_groups):
            result = ready.behind(store, args, agent, LedgerClient, now_ms) or merge_queue.operate(args.action, args.url)
        ready.queue_hold(store, args.slug, agent, args.url, result, LedgerClient, now_ms)
    print(json.dumps(result))


# ruleid: feature-direct-queue-waits-held-turn
def behind(store, args, agent, ledger, clock):
    if agent is None or not store.config(args.slug).merge_groups:
        return None
    return None


# ok: feature-direct-queue-waits-held-turn
def behind(store, args, agent, ledger, clock):
    if agent is None or not store.config(args.slug).merge_groups:
        return None
    first = ahead(store, args.slug, ledger(), agent.task, clock())
    if first is None:
        return None
    return {"waiting": first}
