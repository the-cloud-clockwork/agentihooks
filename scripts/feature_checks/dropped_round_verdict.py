"""Live check that the newest dropped Dev push round behind a red one starts again once, and none does while a newer
round still waits."""

from typing import Any
from unittest.mock import MagicMock, Mock, patch


def _round(run_id: int, conclusion: str, status: str = "completed") -> dict[str, Any]:
    url = f"https://example.com/{run_id}"
    return {"id": run_id, "status": status, "conclusion": conclusion, "html_url": url, "run_attempt": 1}


GREEN, DROPPED, RED = _round(7, "success"), _round(8, "cancelled"), _round(9, "failure")
WAITS = _round(10, "", "queued")


def _started(rounds: list[dict[str, Any]], passes: int) -> list[str]:
    """What the watch starts again over some passes, with a store in memory and no call to GitHub."""
    from scripts.swarm import dev_push_watch

    watch: Any = dev_push_watch
    kept: dict[str, Any] = {watch.key("probe", "done"): "9"}

    def read(_: str, endpoint: str, *__: Any) -> list[dict[str, Any]]:
        return [{"conclusion": "skipped" if "/runs/8/" in endpoint else "failure"}]

    redis = MagicMock()
    redis.get.side_effect = kept.get
    redis.exists.side_effect = kept.__contains__
    redis.set.side_effect = lambda name, value, **_: kept.update({name: value})
    redis.smembers.return_value = set()
    api = Mock(return_value="")
    with patch.object(watch, "_read", side_effect=read), patch.object(watch, "_api", api):
        for _ in range(passes):
            watch._start_dropped(redis, "probe", "o/r", rounds, Mock())
    return [str(call.args[2]) for call in api.call_args_list if "POST" in call.args]


def starts_once() -> bool:
    started = _started([RED, DROPPED, GREEN], 2)
    return len(started) == 1 and started[0].endswith("/runs/8/rerun") and not _started([WAITS, RED, DROPPED, GREEN], 1)
