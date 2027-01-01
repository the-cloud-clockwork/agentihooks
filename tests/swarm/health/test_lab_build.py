"""The ledger holds one finding while the lab scheduler runs a build that stopped being the published dev build longer ago
than the lab's three hour step and its roll take."""

import json
from typing import Any

import pytest

from scripts.swarm import lab_capacity, status
from scripts.swarm.store import RedisStore, SwarmConfig
from scripts.swarm_v2 import image_tag

NOW = 1_800_000_000_000
MINUTE = 60_000
HOUR = 60 * MINUTE
LIMIT = HOUR
NAME = "ghcr.io/org/swarm"
OLD, NEW, NEWER = (f"sha256:{letter * 64}" for letter in "abc")
URL = "http://lab:8800"


class Reply:
    def __init__(self, body: bytes) -> None:
        self.body = body

    def __enter__(self) -> "Reply":
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def read(self) -> bytes:
        return self.body


class Rig:
    """A swarm whose tick reads a played lab and a played registry."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from tests.store_double import StoreDouble

        self.store = RedisStore(StoreDouble())
        self.store.create(SwarmConfig("sw", "/repo", 1, 1))
        self.running, self.published = f"{NAME}@{OLD}", OLD
        self.now, self.down = NOW, False
        self.asked: list[tuple[str, str]] = []
        self.held: dict[str, str] = {}
        self.tags: dict[str, str] = {}
        monkeypatch.setattr(lab_capacity, "urlopen", self.lab)
        monkeypatch.setattr(image_tag, "resolve", self.registry)
        monkeypatch.setattr(image_tag, "images", self.images)
        monkeypatch.setattr(status, "now_ms", lambda: self.now)

    def lab(self, url: str, timeout: float) -> Reply:
        document: dict[str, Any] = {"classes": {}, "slots": {"total": 0, "busy": 0, "free": 0}, "utilisation": 0.0}
        return Reply(json.dumps(document | ({"image": self.running} if self.running else {})).encode())

    def registry(self, repository: str, tag: str, opener: object) -> str:
        self.asked.append((repository, tag))
        if self.down:
            raise image_tag.ImageUnresolved("the registry is unreachable")
        return self.tags.get(tag, self.published)

    def images(self, repository: str, digest: str, opener: object) -> frozenset[str]:
        assert repository == NAME
        return frozenset({self.held.get(digest, digest)})

    def tick(self, now_ms: int) -> list[dict[str, Any]]:
        self.now = now_ms
        lab_capacity.capture(self.store, "sw", URL, now_ms)
        return self.found()

    def found(self) -> list[dict[str, Any]]:
        shown = status.findings(self.store, "sw", self.store.config("sw"), [], [])
        return [finding for finding in shown if finding["kind"] == "lab build behind"]


@pytest.fixture
def rig(monkeypatch: pytest.MonkeyPatch) -> Rig:
    return Rig(monkeypatch)


def overtaken(rig: Rig) -> int:
    """The moment the lab's build was first seen overtaken."""
    assert rig.tick(NOW) == []
    rig.published = NEW
    at = NOW + 10 * MINUTE
    assert rig.tick(at) == []
    return at


@pytest.mark.feature("lab-build-behind")
def test_a_digest_only_lab_level_with_the_lab_tag_is_level_while_dev_is_ahead(rig: Rig) -> None:
    rig.tags = {"lab": OLD, "dev": NEW}
    assert rig.tick(NOW) == []
    assert rig.tick(NOW + 4 * HOUR) == []
    assert rig.asked == [(NAME, "lab")] * 2
    build = lab_capacity.status(rig.store, "sw")["build"]
    assert build["published"] == OLD
    assert build["since"] == 0


@pytest.mark.feature("lab-build-behind")
def test_a_build_overtaken_more_than_an_hour_ago_is_one_finding_that_clears_when_level(rig: Rig) -> None:
    at = overtaken(rig)
    assert rig.tick(at + LIMIT) == []
    [finding] = rig.tick(at + LIMIT + MINUTE)
    assert finding["subject"] == "sw"
    assert finding["summary"] == "the lab runs a build that stopped being the published one 61 minutes ago"
    assert finding["evidence"] == [f"running {NAME}@{OLD}", f"published {NEW}", f"overtaken at {at}"]
    assert finding["threshold"] == "more than 60 minutes behind the published build"
    rig.published = NEWER
    assert len(rig.tick(at + 2 * LIMIT)) == 1
    rig.running = f"{NAME}@{NEWER}"
    assert rig.tick(at + 2 * LIMIT + MINUTE) == []


@pytest.mark.feature("lab-build-behind")
def test_a_digest_only_lab_behind_the_lab_tag_is_found_after_an_hour(rig: Rig) -> None:
    rig.tags = {"lab": OLD, "dev": NEWER}
    assert rig.tick(NOW) == []
    rig.tags["lab"] = NEW
    at = NOW + 5 * MINUTE
    assert rig.tick(at) == []
    assert rig.tick(at + HOUR) == []
    [finding] = rig.tick(at + HOUR + MINUTE)
    assert finding["evidence"] == [f"running {NAME}@{OLD}", f"published {NEW}", f"overtaken at {at}"]
    rig.running = f"{NAME}@{NEW}"
    assert rig.tick(at + HOUR + 2 * MINUTE) == []


@pytest.mark.feature("lab-build-behind")
def test_a_lab_that_holds_the_published_images_under_another_digest_is_level(rig: Rig) -> None:
    rig.published, rig.held = NEW, {OLD: "image", NEW: "image"}
    assert rig.tick(NOW) == []
    assert rig.tick(NOW + LIMIT + MINUTE) == []
    block = lab_capacity.status(rig.store, "sw")
    assert block is not None
    assert block["build"]["since"] == 0
    rig.published = NEWER
    at = NOW + LIMIT + 10 * MINUTE
    assert rig.tick(at) == []
    assert len(rig.tick(at + LIMIT + MINUTE)) == 1


@pytest.mark.feature("lab-build-behind")
def test_a_roll_to_another_build_starts_the_hour_anew(rig: Rig) -> None:
    at = overtaken(rig)
    rig.running, rig.published = f"{NAME}@{NEW}", NEWER
    assert rig.tick(at + LIMIT + MINUTE) == []
    assert rig.tick(at + 2 * LIMIT + MINUTE) == []
    assert len(rig.tick(at + 2 * LIMIT + 2 * MINUTE)) == 1


@pytest.mark.feature("lab-build-behind")
def test_a_silent_registry_neither_raises_nor_clears(rig: Rig) -> None:
    rig.down = True
    assert rig.tick(NOW) == []
    assert rig.tick(NOW + 4 * HOUR) == []
    rig.down, rig.published = False, NEW
    assert rig.tick(NOW + 5 * HOUR) == []
    rig.down = True
    assert len(rig.tick(NOW + 5 * HOUR + LIMIT + MINUTE)) == 1


@pytest.mark.feature("lab-build-behind")
def test_a_lab_reading_older_than_ten_minutes_raises_nothing(rig: Rig) -> None:
    read_at = overtaken(rig) + LIMIT + MINUTE
    assert len(rig.tick(read_at)) == 1
    rig.now = read_at + lab_capacity.FRESH_MS
    assert len(rig.found()) == 1
    rig.now += 1
    assert rig.found() == []


@pytest.mark.feature("lab-build-behind")
def test_a_lab_that_names_no_image_is_compared_with_nothing(rig: Rig) -> None:
    rig.running = ""
    assert rig.tick(NOW) == []
    assert rig.asked == []
    block = lab_capacity.status(rig.store, "sw")
    assert block is not None
    assert "build" not in block


@pytest.mark.feature("lab-build-behind")
def test_a_reading_without_the_image_keeps_the_hour_running(rig: Rig) -> None:
    at = overtaken(rig)
    rig.running = ""
    assert rig.tick(at + 50 * MINUTE) == []
    rig.running = f"{NAME}@{OLD}"
    assert len(rig.tick(at + LIMIT + MINUTE)) == 1


@pytest.mark.feature("lab-build-behind")
def test_a_roll_while_the_registry_is_silent_clears_the_finding_of_the_old_build(rig: Rig) -> None:
    at = overtaken(rig)
    assert len(rig.tick(at + LIMIT + MINUTE)) == 1
    rig.down, rig.running = True, f"{NAME}@{NEWER}"
    assert rig.tick(at + LIMIT + 2 * MINUTE) == []


@pytest.mark.feature("lab-build-behind")
def test_a_registry_request_ends_within_the_lab_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    waits: list[float] = []

    def stall(request: object, timeout: float) -> Reply:
        waits.append(timeout)
        raise TimeoutError("stalled")

    monkeypatch.setattr(lab_capacity, "urlopen", stall)
    assert lab_capacity._published(f"{NAME}@{OLD}") == ""
    assert waits == [lab_capacity.TIMEOUT_S]


@pytest.mark.feature("lab-build-behind")
def test_the_registry_is_asked_once_in_five_minutes_and_at_once_for_another_build(rig: Rig) -> None:
    for minute in (0, 1, 4, 5):
        rig.tick(NOW + minute * MINUTE)
    assert rig.asked == [(NAME, "lab")] * 2
    rig.running = f"{NAME}:release@{NEW}"
    rig.tick(NOW + 6 * MINUTE)
    assert rig.asked[2:] == [(NAME, "release")]
