from typing import Any


def bad_cli_scope() -> None:
    def cmd_merge(args: Any) -> Any:
        context = stalled
        # ruleid: delivery-cli-journal-scope-bypass
        return queue_record.Journal(args.url, context=context)


def good_cli_scope() -> None:
    def cmd_merge(args: Any) -> Any:
        context = {"swarm": args.slug, **stalled} if stalled else None
        # ok: delivery-cli-journal-scope-bypass
        return queue_record.Journal(args.url, context=context)


def bad_squash() -> None:
    def operate(url: str, raw: dict[str, Any], run: Any) -> Any:
        # ruleid: delivery-squash-batching-bypass
        return squash(raw, run)


def good_squash() -> None:
    def operate(url: str, raw: dict[str, Any], run: Any) -> Any:
        evidence = batching_admission(url, raw)
        # ok: delivery-squash-batching-bypass
        return squash(raw, run)


def bad_enqueue() -> None:
    def enqueue() -> Any:
        # ruleid: delivery-enqueue-batching-bypass
        return journaled(journal, "queue", url, raw["headRefOid"], lambda: graphql(QUEUE, variables, run))


def good_enqueue() -> None:
    def enqueue() -> Any:
        evidence.update(batching_admission(url, raw))
        # ok: delivery-enqueue-batching-bypass
        return journaled(journal, "queue", url, raw["headRefOid"], lambda: graphql(QUEUE, variables, run))


def bad_claim() -> None:
    # ruleid: delivery-claim-batching-bypass
    def ready(task: dict[str, Any], rows: dict[str, Any]) -> bool:
        return task["state"] == "open" and not claim_hold.holds(task, rows)


def good_claim() -> None:
    # ok: delivery-claim-batching-bypass
    def ready(task: dict[str, Any], rows: dict[str, Any]) -> bool:
        return task["state"] == "open" and not delivery_batching.held(task, rows) and not claim_hold.holds(task, rows)


def bad_transfer() -> None:
    # ruleid: delivery-transfer-fence-bypass
    def _group(group: list[dict[str, Any]], op: dict[str, Any], known: dict[str, Any]) -> Any:
        known[op["members"][0]]["merged_into"] = group[0]["id"]
        return True


def good_transfer() -> None:
    # ok: delivery-transfer-fence-bypass
    def _group(group: list[dict[str, Any]], op: dict[str, Any], known: dict[str, Any]) -> Any:
        if reason := _fence_error(group, op) or _transfer_error(group, op, known) or _scope_error(group, known):
            refused.append(reason)
            return False
        known[op["members"][0]]["merged_into"] = group[0]["id"]
        return True


def missing_transfer() -> None:
    # ruleid: delivery-transfer-fence-bypass
    def _group(group: list[dict[str, Any]], op: dict[str, Any], known: dict[str, Any]) -> Any:
        if reason := _fence_error(group, op) or _scope_error(group, known):
            refused.append(reason)
            return False
        known[op["members"][0]]["merged_into"] = group[0]["id"]
        return True


def missing_atomic_claim() -> None:
    # ruleid: delivery-atomic-claim-bypass
    def _gated(doc: dict[str, Any], op: dict[str, Any], ctx: Any, task: dict[str, Any]) -> Any:
        return None


def protected_atomic_claim() -> None:
    # ok: delivery-atomic-claim-bypass
    def _gated(doc: dict[str, Any], op: dict[str, Any], ctx: Any, task: dict[str, Any]) -> Any:
        if op["fields"].get("state") == "claimed" and task.get("state") != "claimed" and delivery_batching.held(task, rows):
            ctx.refused.append("related sibling delivery must fold under one owner before claim")
            return False
        return None


def missing_snapshot_fold() -> None:
    # ruleid: delivery-snapshot-fold-bypass
    def _apply(slug: str, ledger: Any, mail: Any, group: list[dict[str, Any]], known: dict[str, Any]) -> Any:
        group[0]["group_members"] = members
        return []


def preserved_snapshot_fold() -> None:
    # ok: delivery-snapshot-fold-bypass
    def _apply(slug: str, ledger: Any, mail: Any, group: list[dict[str, Any]], known: dict[str, Any]) -> Any:
        known[lead]["group_members"] = members
        for member in members:
            known[member]["merged_into"] = lead
        return []
