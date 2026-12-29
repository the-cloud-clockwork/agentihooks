from collections.abc import Callable
from typing import Any


def _kept_merged(cache: Any, urls: list[str]) -> dict[str, Any]:
    return {}


def _pull_address(url: str) -> bool:
    return "/pull/" in url


def every_address(cache: Any) -> Callable[[list[str]], dict[str, Any]]:
    def views(urls: list[str]) -> dict[str, Any]:
        # ruleid: feature-tick-view-asks-pull-requests-only
        kept = _kept_merged(cache, urls)
        # ruleid: feature-tick-view-asks-pull-requests-only
        pending = [url for url in urls if url not in kept]
        return dict.fromkeys(pending)

    return views


def pull_requests_only(cache: Any) -> Callable[[list[str]], dict[str, Any]]:
    def views(urls: list[str]) -> dict[str, Any]:
        pulls = [url for url in urls if _pull_address(url)]
        # ok: feature-tick-view-asks-pull-requests-only
        kept = _kept_merged(cache, pulls)
        # ok: feature-tick-view-asks-pull-requests-only
        pending = [url for url in pulls if url not in kept]
        return dict.fromkeys(pending)

    return views
