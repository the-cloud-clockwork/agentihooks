"""Live check that the reports of a hive's two pods read as one hive, that an agent is judged by its own pod's part until
that part lapses, and that no part is written while pod identity is switched off."""

import json
import os
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

HIVE, FIRST, SECOND = "probe", "pod-0", "pod-1"
NOW = 1_793_166_000_000


class _Keys(dict[str, str]):
    def set(self, key: str, value: str, **_: object) -> None:
        self[key] = value


def _read(switch: str, lapsed: bool) -> tuple[list[str], bool, int]:
    """The agents the hive's report names, whether the first pod's agent is listed where it is judged, and the parts
    kept, after both pods reported and, with ``lapsed``, the first one went quiet and its part ran out."""
    from scripts.hive import parts, pod_identity, registry, reports

    keys, document = _Keys(), reports.key(HIVE)
    members = {FIRST: {"heartbeat_at": NOW}, SECOND: {"heartbeat_at": NOW}}

    def publish(pod: str, name: str) -> dict[str, Any]:
        own = {"names": [name], "observed_at": NOW, "started_at": NOW}
        with patch.object(registry, "member_name", return_value=pod):
            whole = parts.joined(keys, HIVE, document, own, reports.joined)
        keys[document] = json.dumps(whole)
        return whole

    with (
        patch.dict(os.environ, {pod_identity.SETTING: switch}),
        patch.object(registry, "wall_ms", return_value=NOW),
        patch.object(registry, "show", return_value={"members": members}),
    ):
        publish(FIRST, "one")
        whole = publish(SECOND, "two")
        if lapsed:
            members[FIRST]["heartbeat_at"] = NOW - registry.LIVE_MS - 1
            keys.pop(parts.key(document, FIRST), None)
            whole = publish(SECOND, "two")
        agent: Any = SimpleNamespace(name="one", member=FIRST)
        judged = reports.judged(whole, agent) or {"names": []}
    return whole["names"], "one" in judged["names"], len(keys) - 1


def read_as_one() -> bool:
    """Whether two pods read as one hive, a lapsed one takes its agents with it and the switch off keeps no parts."""
    return [_read("true", False), _read("true", True), _read("false", False)] == [
        (["one", "two"], True, 2),
        (["two"], False, 1),
        (["two"], False, 0),
    ]
