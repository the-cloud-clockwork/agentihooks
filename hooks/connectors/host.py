"""Runs the connectors a profile home names, for one session, and turns their blocks into text.

A home names its connectors in its doctrine record, written there from the ``connectors`` key of its profiles. A home
that names none costs one read of that record. A connector that fails, answers badly or stays silent loses its own
text only.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

from hooks import state_file
from hooks.common import log  # pyright: ignore[reportUnknownVariableType]
from hooks.connectors import contract, discovery
from hooks.connectors.attempt import attempt
from hooks.connectors.contract import Block, Connector, ConnectorError, Event
from hooks.connectors.settings import Setting, settings

KIND = "connector"
KEPT, KEPT_S = "connectors", 7 * 24 * 3600
REST_S = 300
STOP_S = 60
CUT = "\n[cut to the size its profile allows]"
Text = tuple[str, str]


@dataclass(frozen=True)
class Caller:
    """Whose session it is: its profile home, None when it names none, its id, its folder and its harness."""

    home: Path | None
    session: str
    cwd: str
    target: str


@dataclass(frozen=True)
class HttpRequest:
    method: str
    path: str
    params: Mapping[str, Any] | None = None
    body: Mapping[str, Any] | None = None
    extra_headers: Mapping[str, str] | None = None
    surface_http_errors: bool = False


@dataclass
class Said:
    """What connectors said at one moment: text for the session, the same by connector for each that answered, and
    who failed and how."""

    texts: list[Text] = field(default_factory=list[Text])
    told: dict[str, list[str]] = field(default_factory=dict[str, list[str]])
    faults: dict[str, str] = field(default_factory=dict[str, str])


def _kept(caller: Caller) -> dict[str, Any]:
    """What the connectors of this one session keep: ``state`` and ``calls`` since the last refresh by connector, and
    ``every``, so that a tool call loads no connector to learn its cadence."""
    return state_file.read(KEPT, caller.session, KEPT_S)


def _keep(caller: Caller, change: Callable[[dict[str, Any]], None]) -> None:
    state_file.update(KEPT, caller.session, KEPT_S, change)


def _loaded(name: str) -> Connector | None:
    try:
        return discovery.load(name)
    except ConnectorError as exc:
        log("connector left out", {"connector": name, "reason": str(exc)})
        return None


def loads(name: str) -> bool:
    """Whether the connector can run; one that cannot leaves the older path of its text in place."""
    return _loaded(name) is not None


def _brain(name: str = "agentibrain") -> Connector | None:
    return _loaded(name) if name in discovery.installed() else None


def _brain_off() -> dict[str, Any]:
    from hooks import config

    return {**config.NO_BRAIN, "BRAIN_WRITER_OUTBOX": str(Path(config.AGENTIHOOKS_HOME) / "brain-outbox")}


def connector_settings(name: str = "agentibrain") -> dict[str, Any]:
    """The brain's settings from its connector; every one stands for a brain that is off where none can tell them. A
    value set under an old name on ``hooks.config`` outweighs both."""
    from hooks import config

    read = getattr(_brain(name), "settings", None)
    answer = attempt(cast(Callable[[], object], read)).answer if callable(read) else None
    told = cast(Mapping[str, Any], answer) if isinstance(answer, Mapping) else dict[str, Any]()
    return {**_brain_off(), **told, **config.set_by_old_names()}


def reload_settings(force: bool = False) -> dict[str, Any]:
    from hooks import config

    changed = config.reload_environment(force=force)
    connector = _brain()
    reload = getattr(connector, "reload_settings", None)
    if callable(reload):
        result = attempt(lambda: reload(force=force))
        if isinstance(result.answer, Mapping):
            changed = changed or bool(cast(Mapping[str, Any], result.answer).get("reloaded"))
    values = connector_settings()
    return {
        "brain_enabled": values.get("BRAIN_ENABLED", False),
        "brain_url": values.get("BRAIN_URL", ""),
        "brain_source_type": values.get("BRAIN_SOURCE_TYPE", "none"),
        "brain_source_path": values.get("BRAIN_SOURCE_PATH", ""),
        "brain_writer_enabled": values.get("BRAIN_WRITER_ENABLED", False),
        "reloaded": changed,
    }


def connector_request(asked: HttpRequest) -> dict[str, Any] | None:
    connector = _brain()
    request = getattr(connector, "request", None)
    if not callable(request):
        return None
    result = attempt(
        lambda: request(
            asked.method,
            asked.path,
            params=asked.params,
            body=asked.body,
            extra_headers=asked.extra_headers,
            surface_http_errors=asked.surface_http_errors,
        )
    )
    return dict(cast(Mapping[str, Any], result.answer)) if isinstance(result.answer, Mapping) else None


def _ask(name: str, connector: Connector, caller: Caller, method: str, prompt: str = "") -> tuple[object, str]:
    """One method's answer and the fault that stands in its place. The connector's state is kept after it, except for a
    caller that names no session. One that hangs is left alone for a while, so it delays a session once and not at
    every prompt."""
    held = _kept(caller) if caller.session else {}
    if cast(dict[str, float], held.get("rests") or {}).get(name, 0) > time.time():
        return None, "left alone after it gave no answer"
    state = cast(dict[str, dict[str, Any]], held.get("state") or {}).get(name, {})
    event = Event(method, caller.session, caller.cwd, caller.target, prompt, state)
    outcome = attempt(lambda: getattr(connector, method)(event))
    if outcome.hung and caller.session:
        until = time.time() + REST_S
        _keep(caller, lambda kept: kept.setdefault("rests", {}).update({name: until}))
    if outcome.fault:
        log("connector failed", {"connector": name, "event": method, "fault": outcome.fault, "detail": outcome.detail})
        return None, outcome.fault
    if caller.session:
        try:
            saved = json.loads(json.dumps(event.state))
        except (TypeError, ValueError) as exc:
            log("connector state not kept", {"connector": name, "event": method, "detail": str(exc)})
        else:
            _keep(caller, lambda kept: kept.setdefault("state", {}).update({name: saved}))
    return outcome.answer, ""


def _cut(text: str, room: int) -> str:
    """The text within *room* bytes, saying so when it lost its end; nothing when not even that fits."""
    if len(text.encode()) <= room:
        return text
    left = room - len(CUT.encode())
    return text.encode()[:left].decode(errors="ignore") + CUT if left > 0 else ""


def _within(
    blocks: Sequence[Block], room: int, overhead: int = 0, chars: int | None = None, char_overhead: int = 0
) -> list[tuple[Block, str]]:
    said: list[tuple[Block, str]] = []
    for block in blocks:
        text = _cut(block.message, max(0, room - overhead))
        if chars is not None and len(text) > max(0, chars - char_overhead):
            left = chars - char_overhead - len(CUT)
            text = text[:left] + CUT if left > 0 else ""
        room -= len(text.encode()) + (overhead if text else 0)
        if chars is not None:
            chars -= len(text) + (char_overhead if text else 0)
        if text or not block.message:
            said.append((block, text))
    return said


def _deliver(
    name: str, setting: Setting, answer: object, said: Said, caller: Caller, connector: Connector, event: str
) -> None:
    from hooks.connectors.channels import reconcile

    banner = f"=== CONNECTOR: {name} ===\n"
    try:
        own = contract.cadence(connector) if getattr(connector, "cadence", None) is not None else None
        chars = setting.max_chars if setting.max_chars is not None else own.max_chars if own else None
        room = setting.max_bytes if setting.explicit_bytes or own is None else 4 * (chars or 0)
        blocks = _within(contract.blocks(answer), room, len(banner.encode()), chars, len(banner))
    except ConnectorError as exc:
        log("connector answer left out", {"connector": name, "reason": str(exc)})
        said.faults[name] = str(exc)
        return
    texts = [
        (KIND if block.severity == "info" else "alert", text) for block, text in blocks if text and not block.channel
    ]
    said.texts += [(kind, f"{banner}{text}") for kind, text in texts]
    said.told[name] = [text for _, text in texts]
    try:
        reconcile(name, str(caller.home or ""), event, blocks)
    except (ConnectorError, ValueError) as exc:
        log("connector channel left out", {"connector": name, "reason": str(exc)})
        said.faults[name] = str(exc)


def ask(caller: Caller, method: str, names: Sequence[str], prompt: str = "") -> Said:
    """What these connectors of the home say to the session at this moment."""
    said = Said()
    for name, setting in settings(caller.home).items():
        connector = _loaded(name) if name in names else None
        if connector is None:
            continue
        answer, fault = _ask(name, connector, caller, method, prompt)
        if fault:
            said.faults[name] = fault
        else:
            _deliver(name, setting, answer, said, caller, connector, method)
    return said


def _configured(name: str, connector: Connector) -> contract.Cadence | None:
    try:
        return contract.cadence(connector)
    except ConnectorError as exc:
        log("connector cadence left out", {"connector": name, "reason": str(exc)})
        return None


def _cadence(named: Mapping[str, Setting]) -> dict[str, int]:
    found: dict[str, int] = {}
    for name, setting in named.items():
        connector = _loaded(name)
        own = _configured(name, connector) if connector else None
        found[name] = ((own.every or 0) if setting.every is None else setting.every) if own else 0
    return found


def begin(caller: Caller) -> None:
    """Start the count of tool calls anew."""
    every = _cadence(settings(caller.home))
    _keep(caller, lambda kept: kept.update(every=every, calls={}, forced=[]))


def due(caller: Caller) -> list[str]:
    named = settings(caller.home)
    every: dict[str, int] = _kept(caller).get("every") or _cadence(named)
    turn: list[str] = []

    def count(kept: dict[str, Any]) -> None:
        calls: dict[str, int] = kept.setdefault("calls", {})
        forced: list[str] = kept.pop("forced", [])
        kept["every"] = every
        for name in named:
            calls[name] = calls.get(name, 0) + 1
            if name in forced or 0 < every.get(name, 0) <= calls[name]:
                calls[name] = 0
                turn.append(name)

    _keep(caller, count)
    return turn


def compact(caller: Caller) -> None:
    named = settings(caller.home)
    forced: list[str] = []
    for name in named:
        connector = _loaded(name)
        if connector is not None:
            _ask(name, connector, caller, contract.COMPACT)
            own = _configured(name, connector)
            if own is not None and own.on_compact and named[name].every != 0:
                forced.append(name)
    every = _cadence(named)
    _keep(caller, lambda kept: kept.update(every=every, calls={}, forced=forced))


def forget(caller: Caller) -> None:
    state_file.drop(KEPT, caller.session)


def _ending(name: str, named: Mapping[str, Setting]) -> Callable[[Event], object] | None:
    """What this connector does with the end of a turn. The brain's package offers nothing for it, so the marker writer
    of agentihooks stands in, once for a home that names the brain twice."""
    from hooks.connectors import brain

    connector = _loaded(name)
    if connector is None:
        return None
    offered = cast(Callable[[Event], object] | None, getattr(connector, contract.STOP, None))
    if offered is None and name == discovery.spelled(brain.NAME, named):
        return brain.ending()
    return offered


def end_turn(name: str, home: Path | None, event: Event) -> None:
    """The job of one connector at the end of a turn, in an interpreter of its own."""
    step = _ending(name, settings(home))
    if step is not None:
        step(event)


def stop(caller: Caller, transcript: str, message: str) -> None:
    """Hand the end of a turn to each connector of the home that takes it. Each gets a detached job, because reading a
    conversation and sending it can take far longer than a hook may."""
    from hooks._async import fork_and_call

    named = settings(caller.home)
    event = Event(contract.STOP, caller.session, caller.cwd, caller.target, transcript=transcript, message=message)
    for name in named:
        if _ending(name, named) is not None:
            job = f"connector-stop-{name}"
            fork_and_call(end_turn, name, caller.home, event, timeout_sec=STOP_S, task_name=job)


def status(caller: Caller, name: str) -> dict[str, Any]:
    """One connector of the home: how often it refreshes, how much it may say, its facets and what it reports."""
    setting = settings(caller.home)[name]
    row: dict[str, Any] = {"every": setting.every, "max_bytes": setting.max_bytes}
    if setting.max_chars is not None:
        row["max_chars"] = setting.max_chars
    try:
        connector = discovery.load(name)
    except ConnectorError as exc:
        return {**row, "loaded": False, "fault": str(exc)}
    own = _configured(name, connector)
    if own is None:
        return {**row, "loaded": True, "fault": "cadence failed"}
    facets = [facet for facet in contract.FACETS if getattr(connector, facet, None) is not None]
    row |= {
        "every": own.every if setting.every is None else setting.every,
        "loaded": True,
        "facets": facets,
    }
    answer, fault = _ask(name, connector, caller, contract.STATUS)
    if fault or not isinstance(answer, Mapping):
        return {**row, "fault": fault or "the status is not a mapping"}
    return {**row, "status": dict(cast(Mapping[str, Any], answer))}
