def bad_squash():
    def operate(url, raw, run):
        # ruleid: delivery-squash-batching-bypass
        return squash(raw, run)


def good_squash():
    def operate(url, raw, run):
        evidence = batching_admission(url, raw)
        # ok: delivery-squash-batching-bypass
        return squash(raw, run)


def bad_enqueue():
    def enqueue():
        # ruleid: delivery-enqueue-batching-bypass
        return journaled(journal, "queue", url, raw["headRefOid"], lambda: graphql(QUEUE, variables, run))


def good_enqueue():
    def enqueue():
        evidence.update(batching_admission(url, raw))
        # ok: delivery-enqueue-batching-bypass
        return journaled(journal, "queue", url, raw["headRefOid"], lambda: graphql(QUEUE, variables, run))


def bad_claim():
    # ruleid: delivery-claim-batching-bypass
    def ready(task, rows):
        return task["state"] == "open" and not claim_hold.holds(task, rows)


def good_claim():
    # ok: delivery-claim-batching-bypass
    def ready(task, rows):
        return task["state"] == "open" and not delivery_batching.held(task, rows) and not claim_hold.holds(task, rows)


def bad_transfer():
    # ruleid: delivery-transfer-fence-bypass
    def _group(group, op, known):
        known[op["members"][0]]["merged_into"] = group[0]["id"]
        return True


def good_transfer():
    # ok: delivery-transfer-fence-bypass
    def _group(group, op, known):
        if reason := _fence_error(group, op) or _transfer_error(group, op, known) or _scope_error(group, known):
            refused.append(reason)
            return False
        known[op["members"][0]]["merged_into"] = group[0]["id"]
        return True


def missing_transfer():
    # ruleid: delivery-transfer-fence-bypass
    def _group(group, op, known):
        if reason := _fence_error(group, op) or _scope_error(group, known):
            refused.append(reason)
            return False
        known[op["members"][0]]["merged_into"] = group[0]["id"]
        return True


def missing_atomic_claim():
    # ruleid: delivery-atomic-claim-bypass
    def _gated(doc, op, ctx, task):
        return None


def protected_atomic_claim():
    # ok: delivery-atomic-claim-bypass
    def _gated(doc, op, ctx, task):
        if op["fields"].get("state") == "claimed" and task.get("state") != "claimed" and delivery_batching.held(task, rows):
            ctx.refused.append("related sibling delivery must fold under one owner before claim")
            return False
        return None


def missing_snapshot_fold():
    # ruleid: delivery-snapshot-fold-bypass
    def _apply(slug, ledger, mail, group, known):
        group[0]["group_members"] = members
        return []


def preserved_snapshot_fold():
    # ok: delivery-snapshot-fold-bypass
    def _apply(slug, ledger, mail, group, known):
        known[lead]["group_members"] = members
        for member in members:
            known[member]["merged_into"] = lead
        return []
