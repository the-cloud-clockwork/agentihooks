"""Weekly quota samples per Claude and Codex subscription account, kept in a bounded Redis list per account that a
passed weekly reset clears; the quota pace sample tick step writes them and the pace budget reads them."""

import json
import time
from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING, Any

from scripts.inbox.record_step import Script, step
from scripts.swarm.keyspace import ROOT
from scripts.swarm.store import PREFIX

if TYPE_CHECKING:
    from scripts.inbox.record_store import Commands

BOUND = 288
API = "api"
DECISION = "quota-capacity"


@dataclass(frozen=True)
class Sample:
    """One reading of an account: when it was observed, its week left, its weekly reset and its live sessions."""

    observed_at: float
    week_left: float
    week_resets_at: int | None
    sessions: int


def now_s() -> float:
    """Return the wall clock in seconds."""
    return time.time()


def key(harness: str, name: str) -> str:
    """Return the Redis list key of the samples of account ``name`` of ``harness``."""
    return f"{ROOT}:quota-pace:{harness}:{name}"


def decision_key(slug: str) -> str:
    """Return the Redis key of the quota decision the swarm ``slug`` stored last, the rows the step samples."""
    return ":".join((PREFIX, slug, DECISION))


def subscription(row: dict[str, Any]) -> bool:
    """Return whether the stored decision row is a Claude or Codex subscription account, not an api one."""
    return row.get("kind") != API and bool(row.get("harness")) and bool(row.get("name"))


def sample(row: dict[str, Any]) -> Sample | None:
    """Return the sample of a stored decision row, or None when it holds no week reading or no upcoming weekly reset,
    the shape capacity rebuilds once the probed reset passed."""
    if row.get("observed_at") is None or row.get("week_left") is None or row.get("week_resets_at") is None:
        return None
    return Sample(float(row["observed_at"]), float(row["week_left"]), int(row["week_resets_at"]), int(row["sessions"]))


def encode(found: Sample) -> str:
    """Return the stored form of a sample."""
    return json.dumps(asdict(found), sort_keys=True)


def decode(raw: str) -> Sample:
    """Return the sample a stored entry holds."""
    return Sample(**json.loads(raw))


APPLY = """
local function field(raw, name)
    return tonumber(string.match(raw, '"' .. name .. '": ([^,}]+)'))
end
local now = tonumber(ARGV[2])
local tail = redis.call('LINDEX', KEYS[1], -1)
local newest = nil
if tail then
    local reset = field(tail, 'week_resets_at')
    if reset and reset <= now then
        redis.call('DEL', KEYS[1])
    else
        newest = field(tail, 'observed_at')
    end
end
if ARGV[1] == '' then
    return 0
end
local reset = field(ARGV[1], 'week_resets_at')
if reset and reset <= now then
    return 0
end
if newest and field(ARGV[1], 'observed_at') <= newest then
    return 0
end
redis.call('RPUSH', KEYS[1], ARGV[1])
redis.call('LTRIM', KEYS[1], -tonumber(ARGV[3]), -1)
return 1
"""


def _passed(resets_at: int | None, now: float) -> bool:
    return resets_at is not None and resets_at <= now


def append(client: Any, name: str, reading: Sample | None, now: float) -> int:
    """Clear an account's list in one atomic pass once its newest sample's weekly reset passed, then append the reading
    when it is newer than the newest kept sample and still inside its own window, keeping at most ``BOUND`` samples;
    1 when it was appended."""
    raw = "" if reading is None else encode(reading)

    def body(commands: "Commands") -> int:
        tail = commands.lindex(name, -1)
        newest = None if tail is None else json.loads(tail)
        if newest and _passed(newest["week_resets_at"], now):
            commands.delete(name)
            newest = None
        if reading is None or _passed(reading.week_resets_at, now):
            return 0
        if newest and reading.observed_at <= newest["observed_at"]:
            return 0
        commands.rpush(name, raw)
        commands.ltrim(name, -BOUND, -1)
        return 1

    return step(client, body, Script(APPLY, (name,), (raw, now, BOUND)))
