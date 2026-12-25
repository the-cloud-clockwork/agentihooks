"""The task completion check: one reviewer for every session and one seat cron that always runs, on a list anybody may
fill."""

from pathlib import Path

import pytest
import yaml

from scripts.inbox.store import InboxStore
from scripts.install import PACKAGE_FEATURES_DIR
from scripts.profiles.render import codex_agent_doc
from scripts.swarm import duty_state, seat_crons
from scripts.swarm.store import RedisStore, SwarmConfig

pytestmark = pytest.mark.unit

REVIEWER = PACKAGE_FEATURES_DIR / "agents" / "task-completion-reviewer.md"


@pytest.mark.feature("task-completion-check")
def test_the_reviewer_ships_for_both_harnesses_without_edit_tools_and_takes_no_word_as_proof() -> None:
    front = yaml.safe_load(REVIEWER.read_text().split("---")[1])
    assert front["name"] == "task-completion-reviewer"
    assert front["tools"] == ["Read", "Grep", "Glob", "Bash"]
    agent = codex_agent_doc(REVIEWER)
    assert agent is not None
    text = str(agent["developer_instructions"])
    assert "never take the word of a master" in text
    assert all(f"- `{state}`:" in text for state in ("not done", "half done", "done", "proven", "not checked"))


@pytest.mark.feature("task-completion-check")
def test_a_paused_swarm_with_an_empty_list_still_runs_the_check_and_the_master_gets_it_without_a_slave(
    tmp_path: Path,
) -> None:
    from tests.store_double import StoreDouble

    store = RedisStore(StoreDouble())
    store.create(SwarmConfig("sw", "/repo", 1, 1, "paused"))
    on = seat_crons.document(store, "sw")
    seat_crons.ensure(on, store.config("sw"), tmp_path)
    assert not (tmp_path / ".agentihooks").exists()
    (cron,) = [view for view in seat_crons.aimed(on, "slave@sw") if view["expression"] == "19,49 * * * *"]
    text = cron["payload"]
    assert "~/.agentihooks/swarm/sw/completion/" in text and "write no task pending into the log" in text
    ladder = [
        "msg send master@sw 'POKE 1'",
        "seat limits hold 'Completion check: TASK' --slug sw",
        "one mail a day to the operator",
    ]
    places = [text.index(step) for step in ladder]
    assert places == sorted(places)
    seat_crons.fire(store, "sw", cron["due"])
    assert text in [item.text for item in InboxStore(store.redis).inbox("master@sw")]


@pytest.mark.feature("task-completion-check")
def test_a_list_somebody_filled_survives_the_next_start(tmp_path: Path) -> None:
    from tests.store_double import StoreDouble

    store = RedisStore(StoreDouble())
    store.create(SwarmConfig("sw", "/repo", 1, 1))
    on = seat_crons.document(store, "sw")
    listed = tmp_path / ".agentihooks" / "swarm" / "sw" / "completion" / "list.md"
    listed.parent.mkdir(parents=True)
    listed.write_text("ledger sw\n")
    seat_crons.ensure(on, store.config("sw"), tmp_path)
    listed.write_text("")
    seat_crons.ensure(on, store.config("sw"), tmp_path)
    assert duty_state.read(store, "sw", "list", tmp_path) == "ledger sw\n"
