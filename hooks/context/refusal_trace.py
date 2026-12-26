"""Refusal trace: each refusal a guard made, recorded when it left the hook.

One JSON line per refusal in ~/.agentihooks/refusals/<session>.jsonl. A condition is recorded where it denies, by its
file, but only when its answer will really stop or change something that leaves the hook — a start-step answer
never does, a post-step deny only when the target can rewrite the output, and an ask only when the target cannot
honor asking. The block or the deny decision that then leaves the hook is recorded by the function that raised or
sent it, unless a condition of the same event already was, so one refusal is one line. Nothing is written outside a
real hook process (``scripts.swarm.hook_process.active``), so a filter run from a CLI command never fabricates a
row with an unknown session and a made-up event.
"""

import json
import logging
import re
import sys
from collections.abc import Generator
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)
_TEXT_MAX = 300
_event: dict[str, Any] = {"payload": {}, "carried": False, "left": False}


def folder() -> Path:
    from hooks import config

    return Path(config.AGENTIHOOKS_HOME) / "refusals"


def _stamp(moment: datetime) -> str:
    return moment.isoformat(timespec="seconds").replace("+00:00", "Z")


def hours_ago(hours: float) -> str:
    return _stamp(datetime.now(timezone.utc) - timedelta(hours=hours))


def begin(payload: dict[str, Any]) -> None:
    """Start the record of the hook event this process answers."""
    _event.update(payload=payload, carried=False, left=False)


def _write(payload: dict[str, Any], guard: str, event: str, step: str, reason: object) -> None:
    from scripts.swarm import hook_process

    if not hook_process.active:
        return
    try:
        from hooks.secrets import redact

        session = re.sub(r"[^A-Za-z0-9_.-]", "_", str(payload.get("session_id") or "")) or "unknown"
        row = {
            "at": _stamp(datetime.now(timezone.utc)),
            "guard": guard,
            "event": event or str(payload.get("hook_event_name") or ""),
            "tool": str(payload.get("tool_name") or ""),
            "step": step,
            "text": redact(" ".join(str(reason).split()), mode="standard")[:_TEXT_MAX],
        }
        folder().mkdir(parents=True, exist_ok=True)
        with (folder() / f"{session}.jsonl").open("a", encoding="utf-8") as file:
            file.write(json.dumps(row) + "\n")
    except (OSError, TypeError, ValueError) as error:
        from hooks.common import log  # pyright: ignore[reportUnknownVariableType]

        log("refusal trace record failed", {"error": str(error)})


def _named(code: Any) -> str:
    return f"{Path(code.co_filename).stem}.{code.co_name}"


def _raised_in(error: BaseException) -> str:
    while error.__cause__ is not None:
        error = error.__cause__
    trace = error.__traceback__
    if trace is None:
        return "unknown"
    while trace.tb_next is not None:
        trace = trace.tb_next
    return _named(trace.tb_frame.f_code)


@contextmanager
def _never_stops() -> Generator[None, None, None]:
    """A record that breaks never stops or changes the refusal it records."""
    try:
        yield
    except Exception:
        logger.exception("refusal trace record failed")


def condition(payload: dict[str, Any], label: str, step: str, reason: object, *, refuses: bool = True) -> None:
    """A condition file answered; only an answer that will really stop or change something is a refusal."""
    if not refuses:
        return
    _event["carried"] = True
    with _never_stops():
        _write(payload, f"condition {label}", "", step, reason)


def block(event: str, error: BaseException) -> None:
    """A block leaves the hook."""
    if not (_event["carried"] or _event["left"]):
        with _never_stops():
            _write(_event["payload"], _raised_in(error), event, "", error)
    _event["left"] = True


def unparsed(reason: str) -> None:
    """A payload that could not be parsed but named a tool-permission event, denied before any event began."""
    with _never_stops():
        _write({}, _named(sys._getframe(1).f_code), "Unknown", "", reason)  # pyright: ignore[reportPrivateUsage]


def decision(event: str, decision: str | None, reason: str) -> None:
    """A permission decision leaves the hook through its one sender; only a deny is a refusal."""
    if decision != "deny":
        return
    if not (_event["carried"] or _event["left"]):
        with _never_stops():
            sender = sys._getframe(2).f_code  # pyright: ignore[reportPrivateUsage]
            _write(_event["payload"], _named(sender), event, "", reason)
    _event["left"] = True


def counts(since: str = "") -> dict[str, dict[str, Any]]:
    """Refusals per guard at or after since: how many, and the time of the last."""
    found: dict[str, dict[str, Any]] = {}
    if not folder().is_dir():
        return found
    for path in sorted(folder().glob("*.jsonl")):
        for row in _rows(path):
            at, guard = str(row.get("at") or ""), str(row.get("guard") or "")
            if guard and at >= since:
                seen = found.setdefault(guard, {"count": 0, "last": ""})
                seen["count"] += 1
                seen["last"] = max(seen["last"], at)
    return found


def _parsed(line: str) -> Any:
    try:
        return json.loads(line)
    except ValueError:
        return None


def _rows(path: Path) -> list[dict[str, Any]]:
    """The rows of one session; none for a file that went while the folder was read."""
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    return [row for row in map(_parsed, lines) if isinstance(row, dict)]
