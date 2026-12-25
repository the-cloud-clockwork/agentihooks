"""A hive of two pods on the store double, with this process acting as whichever pod a test names."""

from typing import Any

import pytest

from scripts.hive import pod_identity, registry


class Pods:
    """``redis`` holds the hive's record with both pods live at ``now``; ``acting`` is the pod this process is."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, redis: Any, hive: str, now: int) -> None:
        self.redis, self.hive, self.now, self.acting = redis, hive, now, "pod-0"
        monkeypatch.setenv("AGENTIHOOKS_STATE_BACKEND", "redis")
        monkeypatch.setenv(pod_identity.SETTING, "true")
        monkeypatch.setattr(registry, "member_name", lambda: self.acting)
        monkeypatch.setattr(registry, "wall_ms", lambda: self.now)
        redis.sadd(registry.INDEX, hive)
        registry.beat(redis, hive, {"heartbeat_at": now})
        self.beat("pod-0", "pod-1")

    def beat(self, *pods: str) -> None:
        for pod in pods:
            registry.join(self.redis, self.hive, pod, self.now)

    def lose(self, *left: str) -> None:
        """Every pod but ``left`` stops beating for longer than a heartbeat lives."""
        self.now += registry.LIVE_MS + 1
        registry.beat(self.redis, self.hive, {"heartbeat_at": self.now})
        self.beat(*left)
