"""Every hold found in the source is registered with the number it moves, or sits on the list of holds that predate
the 48 hour rule, which may only shrink. The one other list, ``STANDING_ORDERS``, names the holds of a standing order of
the operator, which never end by themselves: the swarm's max agents at hub admission, ordered on 6 December 2026, as
its refusal, as the wait for its lock and as the claim it undoes when its lock lapsed; the lane cap there, one of the four holds on a claim he kept on 14 December
2026; and the refusal to close a landing no fresh session showed,
by his reply of 14 December 2026 accepting "Count a fix as done only when a session started after it shows the new
behaviour"; it refuses only landings that change more than text or tests; and the stop of a quick swarm master that
runs no Session Root Cron, refused once for each stop, by his order of 31 December 2026: "we will have a session hook
that will check this on session start and ping the agent and also on agent stop". It grows for such an order alone.

Holds are discovered, never listed by hand: the reasons the claim hold chain calls, every swarm gate by name, and what
the entry functions of the claim, stop, push and close paths refuse. A new hold is its own function, named as its
register entry, which gives its number, the way that number should move and the reader that reads it.
"""

import ast
from concurrent.futures import Future
from types import SimpleNamespace

import pytest

from scripts import seat_priority
from scripts.gates import catalog
from scripts.swarm import claim_hold, hold_expiry
from tests.hub.test_admission import SLUG
from tests.hub.test_admission import rig as rig
from tests.swarm import hold_discovery

FEATURE = "swarm-hold-registered-or-shrinking"
CHAIN = "hold"
PREDATES_RULE = frozenset(
    {
        "fresh_proof",
        "scoped",
        "focused",
        "waits",
        "change_class",
        "build",
        "claim-stop",
        "expert-stop",
        "first-read",
        "identity",
        "intent",
        "nightwatch",
        "one-push",
        "push-stop",
        "quiet",
        "recon",
        "reruns",
        "subagents",
        "trace-plan",
        "watch",
    }
)
LAST = "        or change_class.reason(task, doc)\n    )"
PLANTED = "        or change_class.reason(task, doc)\n        or planted(task)\n    )"
STANDING_ORDERS = {
    "claim": frozenset({"swarm.busy", "swarm.full", "places.refusal", "_claim"}),
    "close": frozenset({"_require_shown"}),
    "stop": frozenset({"quick_root_cron.stop"}),
}
PATHS_PREDATE_RULE = {
    "claim": STANDING_ORDERS["claim"]
    | frozenset(
        {
            "_outdated",
            "admission_view.withdrawal",
            "_kept",
            "_unplaceable",
            "unplaceable",
            "unplaceable 2",
            "unplaceable 3",
            "_seatless",
            "_refusal_held",
            "_claim_refused",
            "_unclaimable",
            "_full",
            "_account_hold",
        }
    ),
    "stop": STANDING_ORDERS["stop"]
    | frozenset(
        {"conditions.stop_block", "master_question.stop", "on_stop", "_swarm_ledger", "stop_reasons"},
    ),
    "push": frozenset(
        {
            "_check_shell_guards",
            "_check_shell_guards 2",
            "_check_shell_guards 3",
            "check_local_tests",
            "check_local_tests 2",
            "check_github_watch",
            "check_github_watch 2",
            "check_github_watch 3",
            "check_approval",
            "_session_cron_refusal",
            "_blocker_checked",
            "check_branch_guard",
            "check_branch_guard 2",
            "check_commit_on_main",
            "check_venv_guard",
            "check_venv_guard 2",
            "_check_tag_config",
            "_check_pr_creation",
            "_check_pr_creation 2",
            "_check_pr_creation 3",
            "check_prepush",
            "check_prepush 2",
            "_lint_steps",
            "_feature_step",
            "_size_step",
            "_comment_step",
            "_fragment_step",
            "_gate_lint_step",
            "_type_step",
            "publish",
            "publish 2",
            "task_row",
            "publishing_root",
            "publishing_root 2",
            "publishing_root 3",
            "publishing_root 4",
            "selected_files",
            "selected_files 2",
            "stage_files",
            "check_build",
            "delivery_branch",
            "grade_and_push",
            "grade_and_push 2",
            "publish_queue.require_unqueued",
            "publish_queue.require_unqueued 2",
            "gate_python",
            "through_lab",
        }
    ),
    "close": STANDING_ORDERS["close"]
    | frozenset(
        {
            "cmd_done",
            "cmd_done 2",
            "cmd_done 3",
            "_worker",
            "_worker 2",
            "_dispatcher_done",
            "done_gate.require_local",
            "review.require_done",
            "idle.declare_wait",
            "waits.on",
            "cmd_ready",
            "cmd_ready 2",
            "_read",
            "_read 2",
            "ready.check",
            "ready.check 2",
            "ready.check 3",
            "ready.check 4",
            "ready.check 5",
            "ready.check 6",
            "check",
            "check 2",
            "check 3",
            "check 4",
            "check 5",
            "check 6",
            "_checkout",
            "_checkout 2",
            "_draft_refusal",
            "staged_compatibility.require",
            "off_dev",
            "off_dev 2",
            "off_dev 3",
            "off_dev 4",
            "refusal",
            "refusal 2",
            "_split_refusal",
            "_split_refusal 2",
            "_unmerged",
            "_unmerged 2",
            "_done_refusal",
            "slice_refusal",
            "slice_refusal 2",
            "slice_refusal 3",
            "fresh_refusal",
            "update_refusal",
            "expert_refusal",
            "outage_refusal",
            "rank_refusal",
            "rank_refusal 2",
            "park_refusal",
        }
    ),
}
PATHS = tuple(PATHS_PREDATE_RULE)
REFUSED = "    if refused:\n        raise BlockAction(refused)\n"
CLOSING = "    refused = done_gate.refuse("
PLANTS = {
    "claim": (
        "scripts.swarm.admission_view",
        'config.state == "running"',
        'config.state == "running" and not planted(task)',
    ),
    "stop": (
        "hooks.hook_manager",
        "or master_question.stop(payload)",
        "or master_question.stop(payload) or planted(payload)",
    ),
    "push": ("hooks.context.prepush_guard", REFUSED, f"    planted(payload)\n{REFUSED}"),
    "close": ("scripts.swarm.cli", CLOSING, f"    planted(row)\n{CLOSING}"),
}
REFUSER = '\n\ndef planted(subject: object) -> None:\n    raise SwarmError("planted")\n'
ADMISSION = ("claim", "scripts.hub.admission", '        if older := self._outdated(request["hive"]):\n')
VIEW = ("claim", "scripts.swarm.admission_view", "    return lambda task: config.state")
CLOSE = ("close", "scripts.swarm.cli", CLOSING)
CHECKOUT = ("close", "scripts.swarm.ready", '    if _git("status", "--porcelain"):\n')
SHAPES = [
    (*ADMISSION, "        if not planted(request):\n            return None\n", {"planted"}),
    (*ADMISSION, "        if slug and planted(request):\n            return None\n", {"planted"}),
    (*ADMISSION, "        if planted(request):\n            print(slug)\n", set[str]()),
    (*VIEW, "    ordered = sorted(rows.values(), key=lambda task: planted(task))\n", set[str]()),
    (*CLOSE, '    if not row:\n        raise PlantedError("planted")\n', {"cmd_done 4"}),
    (*CHECKOUT, '    if not head:\n        raise SwarmError("planted")\n', {"_checkout 3"}),
]


def claim_holds(source: str) -> set[str]:
    """The reasons the ``hold`` function of a claim hold source calls, each by its function or module name."""
    chain = next(node for node in ast.parse(source).body if isinstance(node, ast.FunctionDef) and node.name == CHAIN)
    return {ast.unparse(call.func).split(".")[0] for call in ast.walk(chain) if isinstance(call, ast.Call)}


def discovered(source: str) -> set[str]:
    """Every hold the source and the gate catalogue hold: the claim reasons and the gate names."""
    return claim_holds(source) | set(catalog.defaults())


def unregistered(found: set[str]) -> set[str]:
    """The holds that name no number in ``hold_expiry.HOLDS``."""
    return found - registered()


def claim_source() -> str:
    return hold_discovery.source(claim_hold.__name__)


def planted_source() -> str:
    """The claim hold source with one more reason chained that no hold registers."""
    return claim_source().replace(LAST, PLANTED, 1)


@pytest.mark.feature("swarm-hold-registered-or-shrinking")
def test_every_hold_is_registered_or_on_the_list_that_only_shrinks() -> None:
    assert unregistered(discovered(claim_source())) == PREDATES_RULE


@pytest.mark.feature("swarm-hold-registered-or-shrinking")
def test_the_claim_chain_is_read_from_the_source() -> None:
    assert claim_holds(claim_source()) == {"fresh_proof", "scoped", "focused", "waits", "change_class"}


@pytest.mark.feature("swarm-hold-registered-or-shrinking")
def test_a_planted_hold_with_no_number_turns_the_check_red() -> None:
    planted = planted_source()
    assert planted != claim_source()
    assert unregistered(discovered(planted)) - PREDATES_RULE == {"planted"}


@pytest.mark.feature("swarm-hold-registered-or-shrinking")
def test_a_planted_hold_registered_with_its_number_passes(monkeypatch: pytest.MonkeyPatch) -> None:
    planted = planted_source()
    spec = hold_expiry.HoldSpec("planted", "merged", hold_expiry.UP, hold_expiry.GITHUB)
    monkeypatch.setattr(hold_expiry, "HOLDS", {**hold_expiry.HOLDS, "planted": spec})
    assert unregistered(discovered(planted)) == PREDATES_RULE


@pytest.mark.feature("swarm-hold-registered-or-shrinking")
def test_registering_a_listed_hold_turns_the_check_red_until_the_list_shrinks(monkeypatch: pytest.MonkeyPatch) -> None:
    spec = hold_expiry.HoldSpec("waits", "median_hours_open", hold_expiry.DOWN, hold_expiry.GITHUB)
    monkeypatch.setattr(hold_expiry, "HOLDS", {**hold_expiry.HOLDS, "waits": spec})
    assert unregistered(discovered(claim_source())) == PREDATES_RULE - {"waits"}


def numbered(spec: hold_expiry.HoldSpec) -> bool:
    """Whether the register entry names a number, the way it should move and the reader that reads it."""
    directions = (hold_expiry.DOWN, hold_expiry.UP)
    return spec.metric in hold_expiry.METRICS and spec.direction in directions and spec.read in hold_expiry.READERS


def registered() -> set[str]:
    """The holds whose register entry is complete."""
    return {name for name, spec in hold_expiry.HOLDS.items() if numbered(spec)}


def unregistered_on(path: str, module: str = "", text: str = "") -> set[str]:
    """The holds of one path that no complete register entry names, ``text`` standing in for ``module``'s source."""
    entries = [entry for entry in hold_discovery.ENTRIES if entry.path == path]
    found = {name for entry in entries for name in hold_discovery.holds(entry, text if entry.module == module else "")}
    return {name for name in found if name.split(" ")[0] not in registered()}


def planted_path(path: str) -> tuple[str, str]:
    """One path's module and its source with one more hold, a function that refuses, asked by the path."""
    module, asked, planted = PLANTS[path]
    text = hold_discovery.source(module)
    assert text.count(asked) == 1
    return module, text.replace(asked, planted) + REFUSER


@pytest.mark.feature("swarm-hold-registered-or-shrinking")
def test_the_plants_cover_every_path() -> None:
    assert set(PLANTS) == set(PATHS_PREDATE_RULE) == {entry.path for entry in hold_discovery.ENTRIES}


@pytest.mark.feature("swarm-hold-registered-or-shrinking")
@pytest.mark.parametrize("path", PATHS)
def test_every_hold_of_a_path_is_registered_or_on_the_list_that_only_shrinks(path: str) -> None:
    assert unregistered_on(path) == PATHS_PREDATE_RULE[path]


@pytest.mark.feature("swarm-hold-registered-or-shrinking")
@pytest.mark.parametrize("path", PATHS)
def test_a_hold_planted_on_a_path_with_no_number_turns_the_check_red(path: str) -> None:
    assert unregistered_on(path, *planted_path(path)) - PATHS_PREDATE_RULE[path] == {"planted"}


@pytest.mark.feature("swarm-hold-registered-or-shrinking")
@pytest.mark.parametrize(
    ("metric", "direction", "read"), [("", "up", "github"), ("merged", "", "github"), ("merged", "up", "")]
)
def test_an_entry_without_its_number_direction_or_reader_registers_nothing(
    monkeypatch: pytest.MonkeyPatch, metric: str, direction: str, read: str
) -> None:
    spec = hold_expiry.HoldSpec("planted", metric, direction, read)
    monkeypatch.setattr(hold_expiry, "HOLDS", {**hold_expiry.HOLDS, "planted": spec})
    assert unregistered_on("close", *planted_path("close")) - PATHS_PREDATE_RULE["close"] == {"planted"}


@pytest.mark.feature("swarm-hold-registered-or-shrinking")
@pytest.mark.parametrize(("after", "verdict"), [(20.0, "kept"), (10.0, "retired")])
@pytest.mark.parametrize("path", PATHS)
def test_a_planted_hold_with_its_number_passes_and_is_judged_after_48_hours(
    monkeypatch: pytest.MonkeyPatch, path: str, after: float, verdict: str
) -> None:
    from tests.store_double import StoreDouble

    def reader(repo_dir: str) -> hold_expiry.Measure:
        return lambda metric, since_ms, until_ms: 10.0 if since_ms < 0 else after

    spec = hold_expiry.HoldSpec("planted", "merged", hold_expiry.UP, hold_expiry.GITHUB)
    monkeypatch.setattr(hold_expiry, "HOLDS", {**hold_expiry.HOLDS, "planted": spec})
    monkeypatch.setattr(hold_expiry, "READERS", dict.fromkeys(hold_expiry.READERS, reader))
    assert unregistered_on(path, *planted_path(path)) == PATHS_PREDATE_RULE[path]
    redis = StoreDouble()
    hold_expiry.evaluate_registered(redis, 0, "")
    assert hold_expiry.evaluate_registered(redis, hold_expiry.WINDOW_MS - 1, "") == []
    hold_expiry.evaluate_registered(redis, hold_expiry.WINDOW_MS, "")
    assert hold_expiry.state(redis, "planted")["status"] == verdict
    assert hold_expiry.live(redis, "planted") is (verdict == hold_expiry.KEPT)


@pytest.mark.feature("swarm-hold-registered-or-shrinking")
def test_one_more_refusal_inside_a_listed_function_turns_the_check_red() -> None:
    module, asked, _ = PLANTS["close"]
    refusal = '    if not row:\n        raise SwarmError("planted")\n'
    text = hold_discovery.source(module).replace(asked, refusal + asked)
    assert unregistered_on("close", module, text) - PATHS_PREDATE_RULE["close"] == {"cmd_done 4"}


@pytest.mark.feature("swarm-hold-registered-or-shrinking")
def test_a_call_that_refuses_nothing_is_no_hold() -> None:
    module, asked, _ = PLANTS["close"]
    text = hold_discovery.source(module).replace(asked, "    harmless(row)\n" + asked)
    harmless = "\n\ndef harmless(row: object) -> None:\n    print(row)\n"
    assert unregistered_on("close", module, text + harmless) == PATHS_PREDATE_RULE["close"]


@pytest.mark.feature("swarm-hold-registered-or-shrinking")
@pytest.mark.parametrize(("path", "module", "before", "inserted", "found"), SHAPES)
def test_each_shape_of_refusal_is_found_and_a_harmless_edit_is_not(
    path: str, module: str, before: str, inserted: str, found: set[str]
) -> None:
    text = hold_discovery.source(module)
    assert text.count(before) == 1
    assert unregistered_on(path, module, text.replace(before, inserted + before)) - PATHS_PREDATE_RULE[path] == found


@pytest.mark.feature("swarm-hold-registered-or-shrinking")
def test_every_registered_hold_asks_whether_it_was_retired_before_it_holds() -> None:
    assert set(hold_expiry.HOLDS) - hold_discovery.asked_live() == set()


@pytest.mark.feature("seat-priority-standing-order")
def test_direct_class_order_survives_generic_hold_retirement(rig: SimpleNamespace) -> None:
    store = rig.store
    store.redis.hset(store.key(SLUG, "config"), "max_agents", "1")
    seat_priority.remember(
        store.redis, f"swarm:{SLUG}", seat_priority.Request("expert", "expert"), "expert awaiting a place"
    )
    temporary = hold_expiry.HoldSpec("temporary-class-control", "merged", hold_expiry.UP, hold_expiry.GITHUB)
    holds = {**hold_expiry.HOLDS, temporary.name: temporary}
    hold_expiry.evaluate(store.redis, 0, lambda metric, since, until: 1.0, holds)
    hold_expiry.evaluate(store.redis, hold_expiry.WINDOW_MS, lambda metric, since, until: 1.0, holds)
    assert not hold_expiry.live(store.redis, temporary.name)

    ready: Future[dict[str, list[tuple[str, str]]]] = Future()
    ready.set_result({})
    held = rig.admitter._swarm_priority(SLUG, seat_priority.Request("worker", "eng"), ready, "t1")

    assert held == ""
    store.redis.hset(store.key(SLUG, "config"), "max_agents", "2")
    assert rig.admitter._swarm_priority(SLUG, seat_priority.Request("worker", "eng"), ready, "t1") == ""


@pytest.mark.feature("swarm-hold-registered-or-shrinking")
def test_a_hold_that_never_asks_whether_it_was_retired_is_found() -> None:
    asking = (
        'PLANTED = "planted"\n\n\ndef planted(redis: object) -> bool:\n    return hold_expiry.live(redis, PLANTED)\n'
    )
    assert "planted" not in hold_discovery.asked_live()
    assert "planted" in hold_discovery.asked_live(asking)
