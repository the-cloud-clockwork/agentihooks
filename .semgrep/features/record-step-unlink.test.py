from typing import Any


def checked_and_deleted_in_one_step(step: Any, client: Any, key: str, script: str) -> None:
    step(
        client,
        # ok: feature-record-step-unlinks-only-an-endless-list
        lambda commands: commands.unlink(key) if commands.type(key) == "list" and commands.ttl(key) == -1 else 0,
        script,
    )


def checked_outside_a_step(client: Any, key: str) -> int:
    # ruleid: feature-record-step-unlinks-only-an-endless-list
    return client.unlink(key) if client.type(key) == "list" and client.ttl(key) == -1 else 0


def step_without_the_end(step: Any, client: Any, key: str, script: str) -> None:
    # ruleid: feature-record-step-unlinks-only-an-endless-list
    step(client, lambda commands: commands.unlink(key) if commands.type(key) == "list" else 0, script)


def step_without_the_type(step: Any, client: Any, key: str, script: str) -> None:
    # ruleid: feature-record-step-unlinks-only-an-endless-list
    step(client, lambda commands: commands.unlink(key) if commands.ttl(key) == -1 else 0, script)


def step_that_checks_another_key(step: Any, client: Any, key: str, other: str, script: str) -> None:
    step(
        client,
        # ruleid: feature-record-step-unlinks-only-an-endless-list
        lambda commands: commands.unlink(key) if commands.type(other) == "list" and commands.ttl(other) == -1 else 0,
        script,
    )


def step_that_deletes_through_another_client(step: Any, client: Any, key: str, script: str) -> None:
    step(
        client,
        # ruleid: feature-record-step-unlinks-only-an-endless-list
        lambda commands: client.unlink(key) if commands.type(key) == "list" and commands.ttl(key) == -1 else 0,
        script,
    )
