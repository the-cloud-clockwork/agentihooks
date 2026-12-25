import pytest

from scripts.swarm import quota_view

MINUTE = 60_000


def row(name, state="OPEN", sessions=0, five=80.0, week=60.0, harness="claude"):
    return {
        "harness": harness,
        "name": name,
        "state": state,
        "sessions": sessions,
        "five_left": five,
        "week_left": week,
    }


DECISION = {
    "configured": {"eng": 4, "ci": 1, "plan": 1},
    "effective": {"eng": 2, "ci": 1, "plan": 0},
    "placeable": {"claude": 1, "codex": 0},
    "reason": "accounts are closed; Claude has 1 free seats and Codex has 0 free seats",
    "accounts": [
        row("alpha", "CLOSED", 2, 40.0, 7.5),
        row("beta", sessions=1),
        row("main", "UNKNOWN", 0, None, None, "codex"),
    ],
    "at": 1_000_000,
}


LIVE = {"eng": 2, "ci": 1, "plan": 0}


def test_status_lines_name_each_lane_cap_the_reason_the_change_age_and_every_account():
    assert quota_view.lines(DECISION, 1_000_000 + 5 * MINUTE, LIVE, "manual") == [
        "quota capacity eng 2 of 4, ci 1 of 1, plan 0 of 1, changed 5 minutes ago, because accounts are closed; "
        "Claude has 1 free seats and Codex has 0 free seats",
        "scaling manual, live of ceiling eng 2 of 4, ci 1 of 1, plan 0 of 1, free quota seats claude 1 and codex 0",
        "quota account claude alpha  closed  routing 7.5% left  sessions 2",
        "quota account claude beta  open  routing 60% left  sessions 1",
        "quota account codex main  unknown  routing unknown  sessions 0",
    ]


AUTOSCALE = {
    "ceilings": {"eng": 6, "ci": 2, "plan": 1},
    "pending_raise": {"target": None, "ticks": 0},
    "reason": "Quota seats 4 (claude 3, codex 1); host room 5; ceiling 9 of 9.",
    "host": {"room": 5, "reason": "fits 5"},
}


def test_an_auto_swarm_reads_its_ceilings_and_the_autoscale_reason():
    decision = {**DECISION, "accounts": [], "placeable": {"claude": 3, "codex": 1}, "autoscale": AUTOSCALE}
    assert quota_view.scaling_line(decision, LIVE, "auto") == (
        "scaling auto, live of ceiling eng 2 of 6, ci 1 of 2, plan 0 of 1, free quota seats claude 3 and codex 1, "
        "because Quota seats 4 (claude 3, codex 1); host room 5; ceiling 9 of 9"
    )
    assert quota_view.lines(decision, 1_000_000, LIVE, "auto")[1] == quota_view.scaling_line(decision, LIVE, "auto")


def test_the_mode_comes_from_the_config_not_the_stored_decision():
    decision = {**DECISION, "accounts": [], "autoscale": AUTOSCALE}
    assert quota_view.scaling_line(decision, LIVE, "manual").startswith("scaling manual, live of ceiling eng 2 of 4,")
    assert quota_view.scaling_line(DECISION, LIVE, "auto") == (
        "scaling auto, live of ceiling eng 2 of 4, ci 1 of 1, plan 0 of 1, free quota seats claude 1 and codex 0"
    )


@pytest.mark.feature("swarm-quota-scaling-mode")
def test_a_quota_swarm_names_its_paced_budget_burn_and_hours_to_reset():
    pace = {"claude": {"budget": 3, "burn": 1.5, "hours": 2.0}, "codex": {"budget": 0, "burn": None, "hours": None}}
    decision = {**DECISION, "accounts": [], "autoscale": {**AUTOSCALE, "pace": pace}}
    assert quota_view.scaling_line(decision, LIVE, "quota") == (
        "scaling quota, live of ceiling eng 2 of 6, ci 1 of 2, plan 0 of 1, free quota seats claude 1 and codex 0, "
        "paced budget claude 3 and codex 0, burn per session hour claude 1.5 and codex unknown percent of the week, "
        "hours to reset claude 2.0 and codex unknown, because Quota seats 4 (claude 3, codex 1); host room 5; "
        "ceiling 9 of 9"
    )


def test_a_decision_without_free_seat_counts_names_no_seats():
    decision = {key: value for key, value in DECISION.items() if key != "placeable"}
    assert quota_view.scaling_line(decision, LIVE, "manual") == (
        "scaling manual, live of ceiling eng 2 of 4, ci 1 of 1, plan 0 of 1"
    )


def test_live_counts_every_unfinished_agent_by_lane():
    class Agent:
        def __init__(self, lane, state="working"):
            self.lane, self.state = lane, state

    agents = [Agent("eng"), Agent("eng"), Agent("eng", "finished"), Agent("ci"), Agent("master")]
    assert quota_view.live(agents) == {"eng": 2, "ci": 1, "plan": 0, "review": 0}


def test_codex_routing_left_is_its_week_left():
    codex = row("personal", "REDUCE", 3, None, 35.0, "codex")
    assert quota_view.routing_left(codex) == 35.0
    assert quota_view.routing_left({**codex, "five_left": 20.0}) == 35.0
    assert quota_view.routing_left({**row("alpha", five=None), "week_left": None}) is None
    assert quota_view.lines({**DECISION, "accounts": [codex]}, 1_000_000, LIVE, "manual")[2] == (
        "quota account codex personal  reduce  routing 35% left  sessions 3"
    )
    assert quota_view.page({**DECISION, "accounts": [codex]})["accounts"][0]["routing"] == 35.0


def test_a_change_under_a_minute_old_reads_just_now_and_one_minute_is_singular():
    assert (
        quota_view.lines({**DECISION, "accounts": []}, 1_000_000 + 59_999, LIVE, "manual")[0].split(", ")[3]
        == "changed just now"
    )
    assert (
        quota_view.lines({**DECISION, "accounts": []}, 1_000_000 + MINUTE, LIVE, "manual")[0].split(", ")[3]
        == "changed 1 minute ago"
    )


def test_no_decision_says_capacity_was_not_observed():
    assert quota_view.lines({}, 0, LIVE, "manual") == ["quota capacity has not been observed"]


def test_the_host_room_follows_the_quota_head_line():
    host = {"room": 3, "reason": "2100 MB available memory fits 3 at 700 MB each", "limit": "memory"}
    lines = quota_view.lines({**DECISION, "accounts": [], "host": host}, 1_000_000, LIVE, "manual")
    assert lines[2:] == ["host room 3: 2100 MB available memory fits 3 at 700 MB each"]
    assert len(quota_view.lines({**DECISION, "accounts": []}, 1_000_000, LIVE, "manual")) == 2


def test_an_unknown_host_room_reads_unknown():
    host = {"room": None, "reason": "host unknown: the process files cannot be read, so spawns pass"}
    assert (
        quota_view.host_line(host)
        == "host room unknown: host unknown: the process files cannot be read, so spawns pass"
    )
    assert quota_view.host_line({"room": 0, "reason": "full"}) == "host room 0: full"


def test_routing_left_is_the_lower_window_the_week_alone_or_none_without_a_week() -> None:
    assert quota_view.routing_left(row("a", five=30.0, week=70.0)) == 70.0
    assert quota_view.routing_left(row("a", five=90.0, week=12.0)) == 12.0
    assert quota_view.routing_left(row("a", five=None, week=12.0)) == 12.0
    assert quota_view.routing_left(row("a", five=12.0, week=None)) is None


def test_the_page_reads_each_account_routing_and_the_lane_order():
    assert quota_view.page({}) == {}
    assert quota_view.page(DECISION) == {
        **DECISION,
        "lanes": ["eng", "ci", "plan", "review"],
        "accounts": [
            {**row("alpha", "CLOSED", 2, 40.0, 7.5), "routing": 7.5},
            {**row("beta", sessions=1), "routing": 60.0},
            {**row("main", "UNKNOWN", 0, None, None, "codex"), "routing": None},
        ],
    }


def api_row(harness="claude", sessions=1, weight=25, state="OPEN"):
    return {**row("api", state, sessions, None, None, harness), "kind": "api", "weight": weight}


API_DECISION = {
    **DECISION,
    "accounts": [row("alpha", sessions=2), row("beta", sessions=1), api_row(), api_row("codex", 0, None, "CLOSED")],
}


def test_each_api_line_shows_its_harness_share_against_its_weight():
    assert quota_view.lines(API_DECISION, 1_000_000, LIVE, "manual")[4:] == [
        "quota account claude api  open  api share 25% of 4 sessions against weight 25%  sessions 1",
        "quota account codex api  closed  api share 0% of 0 sessions against no weight  sessions 0",
    ]


def test_the_page_carries_each_api_share():
    accounts = quota_view.page(API_DECISION)["accounts"]
    assert [account.get("share") for account in accounts] == [None, None, 25, 0]


def test_the_api_share_rounds_the_api_percent_of_its_harness_sessions():
    rows = [row("a", sessions=1), api_row(sessions=3), row("cx", sessions=5, harness="codex")]
    assert quota_view.api_share(rows[1], rows) == (75, 4)


@pytest.mark.parametrize("five", [None, 0.0, 90.0])
def test_codex_status_and_page_report_week_remaining(five):
    account = row("a", five=five, week=73.0, harness="codex")
    decision = {**DECISION, "accounts": [account]}
    assert quota_view.routing_left(account) == 73.0
    assert quota_view.lines(decision, decision["at"], LIVE, "manual")[-1] == (
        "quota account codex a  open  routing 73% left  sessions 0"
    )
    assert quota_view.page(decision)["accounts"][0]["routing"] == 73.0


def test_codex_status_keeps_a_missing_week_unknown():
    assert quota_view.routing_left(row("a", five=90.0, week=None, harness="codex")) is None


def test_each_read_account_line_names_its_reading_age_and_an_unread_one_names_none():
    read = {**row("alpha", sessions=2), "observed_at": 1_000.0}
    reserved = {**row("beta", week=30.0), "observed_at": 400.0, "reserved": "held"}
    decision = {**DECISION, "accounts": [read, reserved, row("gamma")]}
    assert quota_view.lines(decision, 1_000_000 + 2 * MINUTE, LIVE, "manual")[2:] == [
        "quota account claude alpha  open  routing 60% left, read 2m ago  sessions 2",
        "quota account claude beta  open  routing 30% left, held, read 12m ago  sessions 0",
        "quota account claude gamma  open  routing 60% left  sessions 0",
    ]
