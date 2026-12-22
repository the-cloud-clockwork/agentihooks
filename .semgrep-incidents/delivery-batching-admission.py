from typing import Any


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


# ruleid: delivery-summary-batching-bypass
def render(limit: int) -> str:
    return f"Delivery requirements: deliver one pull request of at most {limit} files."


# ok: delivery-summary-batching-bypass
def render(limit: int, floor: int) -> str:
    return (
        "Delivery requirements: one complete pull request for related work, "
        f"from AGENTIHOOKS_DELIVERY_MIN_FILES ({floor}) to AGENTIHOOKS_CODEREVIEW_FILELIMIT ({limit}) changed files "
        "without padding, never split. Fold siblings before claim with fenced ownership. "
        "Small deliveries need checked isolation or outage evidence. "
        "Above the cap, send the count to the master. Deliver the source root fix."
    )


# ok: delivery-summary-batching-bypass
def render(limit: int, floor: int) -> str:
    return (
        "Delivery requirements: related work goes to dev, no pull request, "
        f"from AGENTIHOOKS_DELIVERY_MIN_FILES ({floor}) to AGENTIHOOKS_CODEREVIEW_FILELIMIT ({limit}) changed files "
        "without padding, never split. Fold siblings before claim with fenced ownership. "
        "Small deliveries need checked isolation or outage evidence. "
        "Above the cap, send the master the count. Deliver the source root fix."
    )


# ruleid: delivery-summary-batching-bypass
def render(limit: int, floor: int) -> str:
    return (
        "Delivery requirements: related work goes to dev, no pull request, "
        f"up to AGENTIHOOKS_CODEREVIEW_FILELIMIT ({limit}) changed files. Deliver the source root fix."
    )


def missing_transfer() -> None:
    # ruleid: delivery-transfer-fence-bypass
    def _group(group: list[dict[str, Any]], op: dict[str, Any], known: dict[str, Any]) -> Any:
        if reason := _fence_error(group, op) or _scope_error(group, known):
            refused.append(reason)
            return False
        known[op["members"][0]]["merged_into"] = group[0]["id"]
        return True
