import json
import re
import time
from collections.abc import Mapping
from contextlib import closing
from dataclasses import replace
from typing import Any, cast

from scripts.events.bus import BoundedStateReader, Bus, OpensOneStore, PayloadTooLarge, calls_within
from scripts.events.config import BusConfig
from scripts.events.factory import open_bus

from .errors import APIError

LIMIT = 65536
STORES = frozenset({"execution-starts", "hive-presence", "hub-outages"})
KEY = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9_.-]{0,255}")
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:@/-]{0,255}")
EXECUTION = {"name": str, "hive": str, "task": str, "launched_at_ms": int, "source": str}
PRESENCE = {"hive": str, "member": str, "build": str, "heartbeat_ms": int, "draining": bool, "agent_count": int}
OUTAGE = {"first_boot_s": int, "newest_boot_s": int, "opened_ms": int}


def _marker(value: Any) -> str:
    return "set" if value else "unset"


def _scalar(value: Any, kind: type) -> Any:
    if type(value) is not kind:
        return _marker(value)
    if kind is str and not NAME.fullmatch(value):
        return _marker(value)
    if kind is int and value < 0:
        return _marker(value)
    return value


def _fields(
    value: Mapping[str, Any], allowed: Mapping[str, type], delegated: frozenset[str] = frozenset()
) -> dict[str, Any]:
    projected: dict[str, Any] = {}
    redacted: dict[str, int] = {}
    for key, item in value.items():
        if key in delegated:
            continue
        if key in allowed:
            projected[key] = _scalar(item, allowed[key])
        else:
            state = _marker(item)
            redacted[state] = redacted.get(state, 0) + 1
    if redacted:
        projected["redacted"] = redacted
    return projected


def _hives(value: Any) -> dict[str, Any] | str:
    if not isinstance(value, dict):
        return _marker(value)
    hives = cast(dict[str, Any], value)
    if not all(NAME.fullmatch(hive) for hive in hives):
        return _marker(value)
    return {hive: None if at is None else _scalar(at, int) for hive, at in hives.items()}


def _outage(value: dict[str, Any]) -> dict[str, Any]:
    projected = _fields(value, {}, frozenset({"boots", "open"}))
    if "boots" in value:
        boots = value["boots"]
        projected["boots"] = len(cast(dict[str, Any], boots)) if isinstance(boots, dict) else _marker(boots)
    if "open" not in value:
        return projected
    group = value["open"]
    if isinstance(group, dict):
        group = cast(dict[str, Any], group)
        projected["open"] = _fields(group, OUTAGE, frozenset({"hives"}))
        if "hives" in group:
            projected["open"]["hives"] = _hives(group["hives"])
    else:
        projected["open"] = None if group is None else _marker(group)
    return projected


def _project(bucket: str, raw: bytes) -> dict[str, Any] | None:
    if len(raw) > LIMIT:
        raise PayloadTooLarge("state limit")
    value = json.loads(raw)
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ValueError("state shape")
    value = cast(dict[str, Any], value)
    if bucket == "hub-outages":
        return _outage(value)
    if bucket == "hive-presence":
        return _fields(value, PRESENCE)
    projected = _fields(value, {"time": int, "author": str}, frozenset({"data"}))
    if "data" in value:
        data = value["data"]
        projected["data"] = _fields(cast(dict[str, Any], data), EXECUTION) if isinstance(data, dict) else _marker(data)
    return projected


def _entry(bus: Bus, slug: str, bucket: str, key: str) -> dict[str, Any]:
    if bucket == "hub-outages":
        store = bus.state(bucket)
    elif isinstance(bus, OpensOneStore):
        store = bus.swarm_state(slug, bucket)
    else:
        raise TypeError("state reader unavailable")
    if not isinstance(store, BoundedStateReader):
        raise TypeError("bounded reader unavailable")
    entry = store.get_bounded(key, LIMIT)
    result: dict[str, Any] = {"bucket": bucket, "key": key, "present": entry is not None}
    if entry is not None:
        result.update(revision=entry.revision, value=_project(bucket, entry.value))
    return result


def read(slug: str, bucket: str, key: str) -> dict[str, Any]:
    if bucket not in STORES or not KEY.fullmatch(key) or ".." in key:
        raise APIError(400, "schema_invalid", "Invalid store read")
    try:
        with calls_within(5):
            config = BusConfig.from_environ()
            config = replace(
                config, provision=False, reconnect=False, connect_s=2, scoped=config.scoped and bucket != "hub-outages"
            )
            with closing(open_bus(config)) as bus:
                data = _entry(bus, slug, bucket, key)
                data["read_at_ms"] = int(time.time() * 1000)
                return {"data": data}
    except PayloadTooLarge:
        raise APIError(413, "state_too_large", "Store value too large") from None
    except (ValueError, RecursionError):
        raise APIError(502, "state_invalid", "Invalid store value") from None
    except Exception:
        raise APIError(503, "state_unavailable", "Store unavailable") from None


def route(slug: str, path: str, has_query: bool) -> dict[str, Any]:
    if has_query or not re.fullmatch(r"diagnostics/store/[^/]+/[^/]+", path):
        raise APIError(400, "schema_invalid", "Invalid diagnostic read")
    _, _, bucket, key = path.split("/")
    return read(slug, bucket, key)
