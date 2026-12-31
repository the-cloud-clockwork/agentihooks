"""The session checks seventeen landed fixes close on: each holds on the code as it is and fails once its repair is
taken out."""

from __future__ import annotations

import inspect
import json
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from hooks.context import profile_chain
from scripts import ci_proof_names
from scripts.ci_lab import manifest_cache
from scripts.feature_checks import (
    cycle_hub_bounds,
    drain_mark_absent,
    drain_proof_bus,
    drill_slow_looks,
    expert_texts,
    lab_notes_folded,
    login_browser_table,
    lost_layer_catalogue,
    mail_refusal_reason,
    node_supervisor_process,
    proof_missing_names,
    refuted_cause_page,
    retired_long_wait,
    retired_ranking_hold,
    seat_words_week,
    section_page_once,
    shipped_file,
    swarm_lane_row_pick,
)
from scripts.hive import nats_grant
from scripts.mcp_serving import lifespan
from scripts.packaging import failover_drill
from scripts.swarm import fresh_proof, hold_expiry, long_wait, progress_email, seat_words_smoke, swarm_priority
from scripts.swarm_ledger.api import resources
from tests.test_bundle_digests import digested_home
from tests.test_operator_words_check import PROTECTIONS, with_operator_rules

pytestmark = pytest.mark.unit

EXPERTS = f"{PROTECTIONS}- Masters two and up and all experts run at high at most. At most two experts in a swarm.\n"
SEND = """
import json
from pathlib import Path

import _state
import collect


def difference(saved, live, path="document"):
    if isinstance(saved, dict) and isinstance(live, dict):
        for key in sorted({*saved, *live}):
            if key == IGNORED:
                continue
            if found := difference(saved.get(key), live.get(key), f"{path}.{key}"):
                return found
        return ""
    return "" if saved == live else path


def main(argv):
    repo = json.loads(Path(argv[0]).read_text())["repo"]
    copy = json.loads(_state.command("doc", repo))
    changed = difference(copy["document"], collect.read_doc(collect.DOC_ID))
    if changed:
        raise SystemExit(f"send: the document changed at {changed}")
    print(_state.command("send", repo))
"""
ASKED = {"_state.py": ("command",), "collect.py": ("read_doc", "left_items", "DOC_ID", "FRESH_COPY_S")}


def with_send_script(bundle: Path, ignored: str = "contentUri") -> None:
    """Give the bundle a send script that leaves this key of the doc out when it compares."""
    folder = bundle / mail_refusal_reason.FOLDER
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "send.py").write_text(f"IGNORED = {ignored!r}\n{SEND}")
    for name, needed in ASKED.items():
        with (folder / name).open("a") as script:
            script.writelines(f"globals().setdefault({one!r}, None)\n" for one in needed)


def with_browser_table(bundle: Path, rows: dict[str, str] | None = None) -> None:
    """Give the bundle a table of login browsers, without a row unless told otherwise."""
    profile = bundle / "profiles" / "sample"
    profile.mkdir(parents=True, exist_ok=True)
    (profile / "login-browsers.json").write_text(json.dumps(rows or {}))


def loaded(monkeypatch: pytest.MonkeyPatch, bundle: Path) -> None:
    for name in ("AGENTIHOOKS_BUNDLE_PATH", profile_chain.SHARED_BUNDLE_ENV, profile_chain.USER_BUNDLE_ENV):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(profile_chain, "read_state", lambda: {"bundle": {"path": str(bundle)}})


def changed(monkeypatch: pytest.MonkeyPatch, module: ModuleType, name: str, old: str, new: str) -> None:
    """Load this function of the module again with one piece of its source replaced."""
    source = inspect.getsource(getattr(module, name))
    assert source.count(old) == 1
    loaded_again: dict[str, Any] = {}
    exec(compile(source.replace(old, new), str(module.__file__), "exec"), vars(module), loaded_again)
    monkeypatch.setattr(module, name, loaded_again[name])


def shipped(monkeypatch: pytest.MonkeyPatch, path: str, old: str, new: str) -> None:
    """Have the checks read this shipped file with every such piece replaced."""
    read = shipped_file.text
    assert old in read(path)
    monkeypatch.setattr(
        shipped_file, "text", lambda asked: read(asked).replace(old, new) if asked == path else read(asked)
    )


def package(root: Path, softened: str = "") -> Path:
    """A copy of the package texts the expert check reads, the named one without its limit."""
    for name in expert_texts.SAID:
        text = (expert_texts.PACKAGE / name).read_text()
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text.replace("at high at most", "at xhigh") if name == softened else text)
    return root


@pytest.mark.feature("landed-fix-session-checks")
@pytest.mark.parametrize("softened", ["", "loaded rule", *expert_texts.SAID])
def test_the_expert_texts_check_fails_once_a_text_lost_its_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, softened: str
) -> None:
    assert fresh_proof.CHECKS["expert-texts-high-at-most"] is expert_texts.bounded
    rule = PROTECTIONS if softened == "loaded rule" else EXPERTS
    home = with_operator_rules(digested_home(tmp_path / "home", tmp_path / "bundle"), protections=rule)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home))
    assert expert_texts.bounded(package(tmp_path / "package", softened)) is not bool(softened)


@pytest.mark.feature("landed-fix-session-checks")
@pytest.mark.parametrize("fault", ["", "link compared", "text ignored", "reason unsaid", "no script"])
def test_the_mail_check_fails_once_a_link_refuses_or_a_reason_is_lost(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    assert fresh_proof.CHECKS["mail-refusal-names-reason"] is mail_refusal_reason.named
    if fault != "no script":
        with_send_script(tmp_path, {"link compared": "", "text ignored": "text"}.get(fault, "contentUri"))
    if fault == "reason unsaid":
        changed(monkeypatch, progress_email, "main", 'print(f"refused: {exc}")', 'print("refused")')
    loaded(monkeypatch, tmp_path)
    assert mail_refusal_reason.named() is not bool(fault)


@pytest.mark.feature("landed-fix-session-checks")
def test_the_seat_words_check_fails_once_a_spent_login_is_lent(monkeypatch: pytest.MonkeyPatch) -> None:
    check = fresh_proof.CHECKS["seat-words-login-has-week"]
    assert check is seat_words_week.skipped
    assert check() is True
    changed(monkeypatch, seat_words_smoke, "lent", "if login.drained(one.account, now):", "if False:")
    assert check() is False


@pytest.mark.feature("landed-fix-session-checks")
@pytest.mark.parametrize(
    ("script", "old", "new"),
    [
        ("render.js", '"cause refuted" : item.state', "item.state : item.state"),
        ("state.js", "if (refuted.length) return", "if (false) return"),
    ],
)
def test_the_page_check_fails_once_the_row_or_the_wait_hides_the_refuted_cause(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, script: str, old: str, new: str
) -> None:
    check = fresh_proof.CHECKS["refuted-cause-on-page"]
    assert check is refuted_cause_page.told
    assert check() is True
    for name in ("render.js", "state.js"):
        text = (swarm_lane_row_pick.MODULES / name).read_text()
        assert name != script or old in text
        (tmp_path / name).write_text(text.replace(old, new) if name == script else text)
    monkeypatch.setattr(swarm_lane_row_pick, "MODULES", tmp_path)
    assert check() is False


@pytest.mark.feature("landed-fix-session-checks")
@pytest.mark.parametrize("fault", ["code", "start renamed", *proof_missing_names.STARTS])
def test_the_proof_names_check_fails_once_a_missing_test_passes_or_an_action_stops_asking(
    monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    check = fresh_proof.CHECKS["proof-names-missing-tests"]
    assert check is proof_missing_names.refused
    assert check() is True
    if fault == "code":
        changed(monkeypatch, ci_proof_names, "missing", "if not _may_hold(", "if False and not _may_hold(")
    elif fault == "start renamed":
        path, start = next(iter(proof_missing_names.STARTS.items()))
        shipped(monkeypatch, path, start, "renamed")
    else:
        shipped(monkeypatch, fault, proof_missing_names.ASKED, "run: true\n")
    assert check() is False


@pytest.mark.feature("landed-fix-session-checks")
@pytest.mark.parametrize(
    ("name", "old", "new"),
    [
        ("merged", "if key not in unions:", "if True:"),
        ("_fold", "groups.setdefault(outside, set())", "groups.setdefault((*outside, str(len(groups))), set())"),
    ],
)
def test_the_lab_notes_check_fails_once_a_list_or_a_note_is_kept_twice(
    monkeypatch: pytest.MonkeyPatch, name: str, old: str, new: str
) -> None:
    check = fresh_proof.CHECKS["lab-notes-folded"]
    assert check is lab_notes_folded.once
    assert check() is True
    changed(monkeypatch, manifest_cache, name, old, new)
    assert check() is False


@pytest.mark.feature("landed-fix-session-checks")
@pytest.mark.parametrize("beside", ['"$@" &\n    wait "$!"', '"$@" &\n    exec "$@"'])
def test_the_supervisor_check_fails_once_the_supervisor_is_a_child(
    monkeypatch: pytest.MonkeyPatch, beside: str
) -> None:
    check = fresh_proof.CHECKS["node-supervisor-process-one"]
    assert check is node_supervisor_process.replaced
    assert check() is True
    shipped(monkeypatch, node_supervisor_process.SCRIPT, 'exec "$@"', beside)
    assert check() is False


@pytest.mark.feature("landed-fix-session-checks")
@pytest.mark.parametrize(
    ("path", "part"),
    [
        *((drain_proof_bus.PROOF, part) for part in (*drain_proof_bus.WAITS, drain_proof_bus.FIRST_USE)),
        *((drain_proof_bus.SMOKE, part) for part in drain_proof_bus.KEEPS),
    ],
)
def test_the_drain_proof_check_fails_once_a_part_of_the_wait_or_the_log_is_gone(
    monkeypatch: pytest.MonkeyPatch, path: str, part: str
) -> None:
    check = fresh_proof.CHECKS["drain-proof-waits-for-bus"]
    assert check is drain_proof_bus.waited
    assert check() is True
    shipped(monkeypatch, path, part, "")
    assert check() is False


@pytest.mark.feature("landed-fix-session-checks")
def test_the_drain_proof_check_fails_once_the_store_is_used_before_the_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    shipped(monkeypatch, drain_proof_bus.PROOF, "\nif ! timeout 65s", '\nin_store "early"\nif ! timeout 65s')
    assert fresh_proof.CHECKS["drain-proof-waits-for-bus"]() is False


@pytest.mark.feature("landed-fix-session-checks")
@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("limits: {memory: 512Mi}", "limits: {}"),
        ("limits: {memory: 4Gi}", "limits: {}"),
        ("automountServiceAccountToken: false", "automountServiceAccountToken: true"),
        ("  serviceAccountName: cycle-workstation\n", ""),
        ("name: cycle-workstation, namespace", "name: default, namespace"),
    ],
)
def test_the_cycle_hub_check_fails_once_a_bound_is_gone(monkeypatch: pytest.MonkeyPatch, old: str, new: str) -> None:
    check = fresh_proof.CHECKS["cycle-hub-bounded"]
    assert check is cycle_hub_bounds.bounded
    assert check() is True
    shipped(monkeypatch, cycle_hub_bounds.MANIFEST, old, new)
    assert check() is False


@pytest.mark.feature("landed-fix-session-checks")
@pytest.mark.parametrize(
    ("old", "new"), [(".get('draining')", "['draining']"), ('.get("draining", "no")', '["draining"]')]
)
def test_the_drain_mark_check_fails_once_a_reading_needs_the_mark(
    monkeypatch: pytest.MonkeyPatch, old: str, new: str
) -> None:
    check = fresh_proof.CHECKS["drain-mark-may-be-absent"]
    assert check is drain_mark_absent.tolerated
    assert check() is True
    shipped(monkeypatch, drain_mark_absent.SCRIPT, old, new)
    assert check() is False


@pytest.mark.feature("landed-fix-session-checks")
def test_the_section_page_check_fails_once_every_growing_page_is_serialized(monkeypatch: pytest.MonkeyPatch) -> None:
    check = fresh_proof.CHECKS["section-page-sized-once"]
    assert check is section_page_once.sized_once
    assert check() is True
    grown = "reply_size([*selected, row]) - reply_size(selected)"
    changed(monkeypatch, resources, "section_page", "reply_size(row) + (2 if selected else 0)", grown)
    assert check() is False


@pytest.mark.feature("landed-fix-session-checks")
@pytest.mark.parametrize("fault", ["kept once retired", "unregistered", "no grant"])
def test_the_ranking_hold_check_fails_once_the_hold_stays_or_its_reader_has_no_grant(
    monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    check = fresh_proof.CHECKS["retired-ranking-hold-lets-go"]
    assert check is retired_ranking_hold.lets_go
    assert check() is True
    if fault == "unregistered":
        monkeypatch.delitem(hold_expiry.HOLDS, retired_ranking_hold.HOLD)
    elif fault == "no grant":
        left = tuple(name for name in nats_grant.HUB_READERS if name != retired_ranking_hold.READER)
        monkeypatch.setattr(nats_grant, "HUB_READERS", left)
    else:
        asked = 'if not hold_expiry.live(store.redis, "swarm_priority.hold"):'
        changed(monkeypatch, swarm_priority, "hold", asked, "if False:")
    assert check() is False


@pytest.mark.feature("landed-fix-session-checks")
@pytest.mark.parametrize("fault", ["kept once retired", "unregistered"])
def test_the_long_wait_check_fails_once_the_retired_hold_stays(monkeypatch: pytest.MonkeyPatch, fault: str) -> None:
    check = fresh_proof.CHECKS["retired-long-wait-lets-go"]
    assert check is retired_long_wait.lets_go
    assert check() is True
    if fault == "unregistered":
        monkeypatch.delitem(hold_expiry.HOLDS, retired_long_wait.HOLD)
    else:
        asked = ' if hold_expiry.live(work.store.redis, "long-wait") else None'
        changed(monkeypatch, long_wait, "run", asked, "")
    assert check() is False


@pytest.mark.feature("landed-fix-session-checks")
def test_the_lost_layer_check_fails_once_the_home_is_built_without_its_bundle(monkeypatch: pytest.MonkeyPatch) -> None:
    check = fresh_proof.CHECKS["lost-layer-keeps-catalogue"]
    assert check is lost_layer_catalogue.kept
    assert check() is True
    changed(monkeypatch, lifespan, "source_home", " or _layer_gone(rendered)", "")
    assert check() is False


@pytest.mark.feature("landed-fix-session-checks")
@pytest.mark.parametrize("fault", ["", "row", "no table"])
def test_the_login_table_check_fails_once_a_login_has_a_browser(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    assert fresh_proof.CHECKS["login-browser-table-empty"] is login_browser_table.empty
    if fault != "no table":
        with_browser_table(tmp_path, {"someone@example.com": "a browser"} if fault else None)
    loaded(monkeypatch, tmp_path)
    assert login_browser_table.empty() is not bool(fault)


@pytest.mark.feature("landed-fix-session-checks")
@pytest.mark.parametrize(("name", "value"), [("HOLDER_LOOKS", 1), ("HOLDER_LOOKS", 2)])
def test_the_drill_check_fails_once_slow_looks_end_the_wait(
    monkeypatch: pytest.MonkeyPatch, name: str, value: int
) -> None:
    check = fresh_proof.CHECKS["drill-outlasts-slow-looks"]
    assert check is drill_slow_looks.outlasted
    assert check() is True
    monkeypatch.setattr(failover_drill, name, value)
    assert check() is False


@pytest.mark.feature("landed-fix-session-checks")
def test_a_file_the_checkout_lacks_is_read_from_dev(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.feature_checks import pages_from_home

    asked: list[str] = []
    monkeypatch.setattr(pages_from_home, "read", lambda url: asked.append(url) or "from dev")
    monkeypatch.setattr(shipped_file, "ROOT", tmp_path)
    assert shipped_file.text("deploy/one.sh") == "from dev"
    assert asked == [f"https://raw.githubusercontent.com/{pages_from_home.REPO}/dev/deploy/one.sh"]
    (tmp_path / "one.sh").write_text("from here")
    assert shipped_file.text("one.sh") == "from here"
    assert len(asked) == 1
