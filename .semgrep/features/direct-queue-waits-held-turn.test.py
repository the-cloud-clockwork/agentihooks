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
        result = _behind(store, args, agent)
        if result is None:
            with merge_queue.queue_admission.using(store.config(args.slug).merge_groups):
                result = merge_queue.operate(args.action, args.url)
        ready.queue_hold(store, args.slug, agent, args.url, result, LedgerClient, now_ms)
    print(json.dumps(result))


# ruleid: feature-direct-queue-waits-held-turn
def _behind(store, args, agent):
    if agent is None or not store.config(args.slug).merge_groups:
        return None
    return None


# ok: feature-direct-queue-waits-held-turn
def _behind(store, args, agent):
    if agent is None or not store.config(args.slug).merge_groups:
        return None
    first = ready.ahead(store, args.slug, LedgerClient(), agent.task, now_ms())
    if first is None:
        return None
    return {"waiting": first}
