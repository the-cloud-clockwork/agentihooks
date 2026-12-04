from typing import Any


async def snapshot(
    js: Any, redis: Any, *, swarms: list[str] | None = None, tasks: dict[str, list[dict[str, Any]]] | None = None
) -> dict[str, Any]:
    raise NotImplementedError


def compare(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    raise NotImplementedError


def main(argv: list[str] | None = None) -> int:
    raise NotImplementedError
