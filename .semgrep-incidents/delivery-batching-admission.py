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
