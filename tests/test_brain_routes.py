import json
import os
from pathlib import Path

import pytest

from hooks.connectors import host
from hooks.context import brain_routes
from scripts.swarm import brain_binding
from tests import sv2_gat01_cases
from tests.sv2_gat01_cases import Home

pytestmark = pytest.mark.unit

EVIDENCE = Path(__file__).resolve().parents[1] / "evidence" / "SV2-GAT-01"
PERSONAL = "http://localhost:8104"
RESEARCH = "https://research-brain.example.test"


@pytest.fixture
def inputs():
    return json.loads(sv2_gat01_cases.FIXTURE.read_text(encoding="utf-8"))


@pytest.fixture
def home(inputs, tmp_path):
    return Home(inputs, tmp_path)


def _refused(environ, reason):
    with pytest.raises(brain_routes.Refused) as raised:
        brain_routes.resolve(environ)
    assert str(raised.value) == reason


def _routes(home, inputs, **changes):
    doc = {**inputs["routes"], **changes}
    home.write_routes(doc)
    return doc


def test_paths_follow_the_agentihooks_home_and_the_routes_variable(tmp_path):
    assert brain_routes.home({"HOME": str(tmp_path)}) == tmp_path / ".agentihooks"
    assert brain_routes.path({"AGENTIHOOKS_HOME": str(tmp_path)}) == tmp_path / "brain-routes.json"
    assert brain_routes.store({"AGENTIHOOKS_HOME": str(tmp_path)}) == tmp_path / "brain-routes"


def test_without_a_routes_file_or_swarm_binding_the_legacy_path_is_left_alone(tmp_path):
    environ = {"AGENTIHOOKS_HOME": str(tmp_path), "BRAIN_URL": "https://anything.example.test"}
    assert brain_routes.resolve(environ) is None
    assert brain_routes.apply(environ) is None
    assert environ == {"AGENTIHOOKS_HOME": str(tmp_path), "BRAIN_URL": "https://anything.example.test"}


def test_the_personal_default_routes_with_its_own_credential(home):
    environ = home.environ(KB_ROUTER_TOKEN="fxkb1", BRAIN_HTTP_TOKEN="fxold1")
    receipt = brain_routes.apply(environ)
    assert environ["BRAIN_URL"] == PERSONAL and environ["BRAIN_HTTP_TOKEN"] == "fxpersonal1"
    assert "KB_ROUTER_TOKEN" not in environ
    assert {k: receipt[k] for k in ("status", "route", "origin", "generation")} == {
        "status": "routed",
        "route": "personal",
        "origin": PERSONAL,
        "generation": 1,
    }
    assert json.loads(environ[brain_routes.RECEIPT]) == receipt


def test_an_explicit_route_wins_over_the_default_and_drops_its_trailing_slash(home):
    environ = home.environ(**{brain_routes.VARIABLE: "research"})
    assert brain_routes.apply(environ)["route"] == "research"
    assert environ["BRAIN_URL"] == RESEARCH and environ["BRAIN_HTTP_TOKEN"] == "fxresearch1"


def test_an_allowlisted_session_brain_url_is_replaced_by_the_route(home):
    environ = home.environ(BRAIN_URL=RESEARCH + "/v1")
    assert brain_routes.apply(environ)["route"] == "personal"
    assert environ["BRAIN_URL"] == PERSONAL


def test_a_swarm_session_takes_its_binding_over_an_explicit_route(home, inputs):
    environ = home.swarm(**{brain_routes.VARIABLE: "research"})
    receipt = brain_routes.apply(environ)
    assert (receipt["route"], receipt["origin"], receipt["generation"]) == (
        "swarm",
        inputs["swarm_binding"]["origins"]["lan"]["api"],
        0,
    )
    assert "BRAIN_URL" not in environ


def test_the_swarm_revision_names_its_instance(home):
    environ = home.swarm()
    other = {**environ, brain_binding.VARIABLE: json.dumps({**brain_binding.current(environ), "instance": "other"})}
    assert brain_routes.resolve(environ)["revision"] != brain_routes.resolve(other)["revision"]


def test_a_refused_swarm_binding_refuses_the_brain(home):
    environ = home.environ(**{brain_binding.VARIABLE: json.dumps({"status": "refused", "reason": "r"})})
    _refused(environ, "the swarm brain binding refused this session")


def test_a_swarm_session_refuses_a_repository_brain_url(home, inputs):
    environ = home.swarm(**inputs["repository_override"])
    receipt = brain_routes.apply(environ)
    assert receipt == {"status": "refused", "reason": brain_routes.UNAUTHORIZED_URL}
    for key in brain_routes.SESSION_KEYS:
        assert key not in environ
    log = brain_routes.store(environ) / "brain_route_resolution_failures.jsonl"
    assert json.loads(log.read_text()) == {"route": "swarm", "reason": brain_routes.UNAUTHORIZED_URL}


def test_a_swarm_session_keeps_its_own_brain_url(home, inputs):
    api = inputs["swarm_binding"]["origins"]["lan"]["api"]
    environ = home.swarm(BRAIN_URL=api + "/v1", BRAIN_HTTP_TOKEN="fxswarmapi1")
    assert brain_routes.apply(environ)["route"] == "swarm"
    assert (environ["BRAIN_URL"], environ["BRAIN_HTTP_TOKEN"]) == (api + "/v1", "fxswarmapi1")


def test_an_explicit_route_names_the_failure_dimension(home):
    environ = home.environ(**{brain_routes.VARIABLE: "attacker"})
    brain_routes.apply(environ)
    log = brain_routes.store(environ) / "brain_route_resolution_failures.jsonl"
    assert json.loads(log.read_text())["route"] == "attacker"


def test_a_repository_brain_url_is_refused_and_counted_without_disclosure(home, inputs):
    environ = home.environ(**inputs["repository_override"], KB_ROUTER_TOKEN="fxkb1")
    receipt = brain_routes.apply(environ)
    assert receipt == {"status": "refused", "reason": brain_routes.UNAUTHORIZED_URL}
    assert json.loads(environ[brain_routes.RECEIPT]) == receipt
    for key in brain_routes.SESSION_KEYS:
        assert key not in environ
    assert environ["BRAIN_ENABLED"] == environ["BRAIN_WRITER_ENABLED"] == "false"
    log = brain_routes.store(environ) / "brain_route_resolution_failures.jsonl"
    assert log.read_text() == json.dumps({"route": "default", "reason": brain_routes.UNAUTHORIZED_URL}) + "\n"
    assert brain_routes.failures(environ) == 1


def test_failures_read_zero_without_a_log_and_counting_names_an_unwritable_home(tmp_path):
    blocked = tmp_path / "file"
    blocked.write_text("")
    environ = {"AGENTIHOOKS_HOME": str(blocked)}
    assert brain_routes.failures(environ) == 0
    with pytest.raises(OSError):
        brain_routes._count(environ, "r")


@pytest.mark.parametrize("mode", [0o644, 0o640, 0o604, 0o620, 0o602, 0o610, 0o601])
def test_a_routes_file_others_can_write_is_refused(home, inputs, mode):
    home.write_routes(inputs["routes"], mode=mode)
    _refused(home.environ(), "the brain routes file is not an operator owned file")


def test_a_routes_symlink_is_refused(home, inputs, tmp_path):
    target = home.write_routes(inputs["routes"])
    moved = tmp_path / "elsewhere.json"
    target.rename(moved)
    target.symlink_to(moved)
    _refused(home.environ(), "the brain routes file is not an operator owned file")


def test_a_routes_file_owned_by_another_user_is_refused(home, monkeypatch):
    monkeypatch.setattr(brain_routes.os, "getuid", lambda: -1)
    _refused(home.environ(), "the brain routes file is not an operator owned file")


def test_unreadable_or_shapeless_routes_files_are_refused(home):
    found = home.agentihooks / "brain-routes.json"
    found.write_text("{")
    _refused(home.environ(), "the brain routes file is not readable JSON")
    for doc in ([], {"routes": []}, {}):
        found.write_text(json.dumps(doc))
        _refused(home.environ(), "the brain routes file names no routes")


def test_an_unknown_explicit_route_and_a_missing_default_are_refused(home, inputs):
    _refused(home.environ(**{brain_routes.VARIABLE: "attacker"}), "no authorized brain route named attacker")
    _routes(home, inputs, default=None)
    _refused(home.environ(), "no default brain route")
    _routes(home, inputs, default=["personal"])
    _refused(home.environ(), "no default brain route")
    _routes(home, inputs, routes={"personal": "x"})
    _refused(home.environ(), "no default brain route")


@pytest.mark.parametrize(
    "api, allow",
    [
        ("https://unlisted.example.test", [RESEARCH]),
        ("http://research-brain.example.test", ["http://research-brain.example.test"]),
        ("https://u:p@research-brain.example.test", [RESEARCH]),
        ("https://research-brain.example.test?x=1", [RESEARCH]),
        ("https://research-brain.example.test#x", [RESEARCH]),
        ("https://u@research-brain.example.test", [RESEARCH]),
        ("https:///path", ["https://"]),
    ],
)
def test_a_route_outside_the_allowlist_is_refused(home, inputs, api, allow):
    _routes(home, inputs, allow=allow, routes={"personal": {"api": api, "token_env": "BRAIN_PERSONAL_TOKEN"}})
    _refused(home.environ(), "the route endpoint is not an allowlisted brain origin")


@pytest.mark.parametrize("api, allow", [(None, [RESEARCH]), (3, [RESEARCH]), (RESEARCH, RESEARCH), (RESEARCH, None)])
def test_a_route_without_an_endpoint_or_allow_list_is_refused(home, inputs, api, allow):
    _routes(home, inputs, allow=allow, routes={"personal": {"api": api, "token_env": "BRAIN_PERSONAL_TOKEN"}})
    _refused(home.environ(), "the route names no allowlisted endpoint")


@pytest.mark.parametrize("host", ["localhost", "127.0.0.1", "[::1]"])
def test_plain_http_is_allowed_only_on_loopback(home, inputs, host):
    url = f"http://{host}:9"
    _routes(home, inputs, allow=[url], routes={"personal": {"api": url, "token_env": "BRAIN_PERSONAL_TOKEN"}})
    assert brain_routes.resolve(home.environ())["api"] == url


def test_allowlist_origins_compare_case_insensitively(home, inputs):
    _routes(
        home,
        inputs,
        allow=["HTTPS://Research-Brain.example.test"],
        routes={"personal": {"api": RESEARCH, "token_env": "BRAIN_PERSONAL_TOKEN"}},
    )
    assert brain_routes.resolve(home.environ())["api"] == RESEARCH


@pytest.mark.parametrize("reference", [None, "", "lower_case", "BRAIN_HTTP_TOKEN", "KB_ROUTER_TOKEN", "BRAIN_URL", 3])
def test_a_route_must_name_a_dedicated_credential_variable(home, inputs, reference):
    _routes(home, inputs, routes={"personal": {"api": PERSONAL, "token_env": reference}})
    _refused(home.environ(), "route personal names no dedicated credential variable")


def test_an_unset_credential_is_refused(home):
    environ = home.environ(BRAIN_PERSONAL_TOKEN="")
    _refused(environ, "credential BRAIN_PERSONAL_TOKEN is unset")


@pytest.mark.parametrize("revision", ["2", True, 1.0, None])
def test_the_routes_revision_must_be_an_integer(home, inputs, revision):
    _routes(home, inputs, revision=revision)
    _refused(home.environ(), "the brain routes revision is not an integer")


def test_a_routes_file_without_a_revision_is_generation_zero(home, inputs):
    doc = {k: v for k, v in inputs["routes"].items() if k != "revision"}
    home.write_routes(doc)
    assert brain_routes.resolve(home.environ())["generation"] == 0


def test_the_revision_changes_with_the_route_or_the_allowlist(home, inputs):
    first = brain_routes.resolve(home.environ())
    assert first["revision"] == brain_routes.resolve(home.environ())["revision"]
    _routes(home, inputs, allow=[*inputs["routes"]["allow"], "https://more.example.test"])
    assert brain_routes.resolve(home.environ())["revision"] != first["revision"]
    _routes(home, inputs, routes={"personal": {"api": PERSONAL, "token_env": "BRAIN_OTHER_TOKEN"}})
    assert brain_routes.resolve(home.environ(BRAIN_OTHER_TOKEN="fx2"))["revision"] != first["revision"]


def test_the_allowlist_order_does_not_change_the_revision(home, inputs):
    first = brain_routes.resolve(home.environ())["revision"]
    _routes(home, inputs, allow=list(reversed(inputs["routes"]["allow"])))
    assert brain_routes.resolve(home.environ())["revision"] == first


def _remembered(environ, session="s1"):
    return json.loads((brain_routes.store(environ) / "sessions" / f"{session}.json").read_text())


def test_remember_without_a_receipt_or_with_an_unsafe_session_writes_nothing(home):
    environ = home.environ()
    assert brain_routes.remember(environ, "s1") is None
    brain_routes.apply(environ)
    assert brain_routes.remember(environ, "../escape") is None
    assert brain_routes.remember(environ, "") is None
    assert not brain_routes.store(environ).exists()


def test_remember_tracks_fresh_same_invalidated_and_stale(home, inputs):
    first = home.environ()
    brain_routes.apply(first)
    old = json.loads(first[brain_routes.RECEIPT])
    assert brain_routes.remember(first, "s1") == "fresh"
    assert _remembered(first) == old
    assert brain_routes.remember(first, "s1") == "same"
    home.write_routes(inputs["changed_routes"])
    second = home.environ()
    brain_routes.apply(second)
    assert brain_routes.remember(second, "s1") == "invalidated"
    assert brain_routes.remember(first, "s1") == "stale"
    assert _remembered(first) == json.loads(second[brain_routes.RECEIPT])


def test_a_refused_receipt_replaces_a_routed_one(home, inputs):
    first = home.environ()
    brain_routes.apply(first)
    brain_routes.remember(first, "s1")
    refused = home.environ(**inputs["repository_override"])
    brain_routes.apply(refused)
    assert brain_routes.remember(refused, "s1") == "invalidated"
    assert _remembered(first) == {"status": "refused", "reason": brain_routes.UNAUTHORIZED_URL}


def test_a_corrupt_stored_receipt_is_treated_as_fresh(home):
    environ = home.environ()
    brain_routes.apply(environ)
    found = brain_routes.store(environ) / "sessions" / "s1.json"
    found.parent.mkdir(parents=True)
    found.write_text("{")
    assert brain_routes.remember(environ, "s1") == "fresh"


def test_a_refused_session_after_a_routed_one_still_invalidates_its_receipt(home, inputs):
    routed = home.environ()
    brain_routes.apply(routed)
    assert brain_routes.remember(routed, "s1") == "fresh"
    home.write_routes({**inputs["routes"], "allow": [RESEARCH]})
    refused = home.environ()
    brain_routes.apply(refused)
    assert refused["BRAIN_ENABLED"] == "false"
    assert brain_routes.remember(refused, "s1") == "invalidated"
    assert _remembered(refused)["status"] == "refused"


@pytest.mark.feature("brain-route-remembered-at-start")
@pytest.mark.parametrize("enabled", ["true", "false"])
def test_every_start_remembers_the_route_whatever_the_brain_says(
    home: Home, monkeypatch: pytest.MonkeyPatch, enabled: str
) -> None:
    from hooks.connectors import lifecycle

    environ = home.environ()
    brain_routes.apply(environ)
    for name, value in {**environ, "BRAIN_ENABLED": enabled, "AGENTIHOOKS_CONNECTORS": ""}.items():
        monkeypatch.setenv(name, value)
    for session in ("s1", "helper"):
        lifecycle.start(session, "")
        assert _remembered(environ, session) == json.loads(environ[brain_routes.RECEIPT])


@pytest.mark.feature("brain-route-remembered-at-start")
def test_a_route_that_cannot_be_kept_costs_no_start(monkeypatch: pytest.MonkeyPatch) -> None:
    from unittest.mock import Mock

    from hooks.connectors import lifecycle

    logged = Mock()
    monkeypatch.setattr(lifecycle, "log", logged)
    monkeypatch.setattr(brain_routes, "remember", Mock(side_effect=OSError("full")))
    lifecycle.start("s1", "")
    logged.assert_called_once_with("brain route not kept", {"session_id": "s1", "detail": "full"})


@pytest.mark.feature("brain-route-remembered-at-start")
@pytest.mark.parametrize("receipt", ["5", "[]", "{}", '"routed"', '{"status": "routed", "generation": "2"}'])
def test_a_receipt_of_another_shape_costs_no_start(home: Home, monkeypatch: pytest.MonkeyPatch, receipt: str) -> None:
    from hooks.connectors import lifecycle

    environ = home.environ()
    for name, value in {**environ, brain_routes.RECEIPT: receipt, "AGENTIHOOKS_CONNECTORS": ""}.items():
        monkeypatch.setenv(name, value)
    lifecycle.start("s1", "")
    assert not (brain_routes.store(environ) / "sessions" / "s1.json").exists()


@pytest.mark.feature("brain-route-remembered-at-start")
@pytest.mark.parametrize("kept", ["5", "[1]", "{}", '{"status": "routed", "generation": "2"}'])
def test_a_stored_receipt_of_another_shape_is_treated_as_fresh(home: Home, kept: str) -> None:
    environ = home.environ()
    brain_routes.apply(environ)
    found = brain_routes.store(environ) / "sessions" / "s1.json"
    found.parent.mkdir(parents=True)
    found.write_text(kept, encoding="utf-8")
    assert brain_routes.remember(environ, "s1") == "fresh"
    assert _remembered(environ) == json.loads(environ[brain_routes.RECEIPT])


@pytest.fixture
def hook_env(home, monkeypatch):
    from hooks import config

    for key in (
        "BRAIN_URL",
        "BRAIN_HTTP_TOKEN",
        "KB_ROUTER_TOKEN",
        "BRAIN_ENABLED",
        "BRAIN_WRITER_ENABLED",
        "BRAIN_SOURCE_TYPE",
        brain_binding.VARIABLE,
        brain_routes.VARIABLE,
        brain_routes.RECEIPT,
    ):
        monkeypatch.delenv(key, raising=False)
    for key, value in home.environ(AGENTIBRAIN_HOME=str(home.root / ".agentibrain")).items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(config, "_FILE_OWNED_KEYS", set())
    monkeypatch.setattr(config, "_ENV_FINGERPRINT", config._ENV_FINGERPRINT)
    return config


def test_a_config_reload_routes_the_session_brain(hook_env):
    resolved = host.reload_settings(force=True)
    assert (resolved["brain_url"], resolved["brain_enabled"]) == (PERSONAL, True)
    assert (os.environ["BRAIN_HTTP_TOKEN"], hook_env.BRAIN_HTTP_TOKEN_SET) == ("fxpersonal1", True)


def test_a_config_reload_refuses_a_repository_brain_url(hook_env, inputs, monkeypatch):
    for key, value in inputs["repository_override"].items():
        monkeypatch.setenv(key, value)
    resolved = host.reload_settings(force=True)
    assert (resolved["brain_url"], resolved["brain_enabled"], resolved["brain_writer_enabled"]) == ("", False, False)
    assert "BRAIN_HTTP_TOKEN" not in os.environ
    assert hook_env.BRAIN_HTTP_TOKEN_SET is False


def test_config_routes_the_brain_after_the_swarm_guard(hook_env, monkeypatch):
    calls = []
    monkeypatch.setattr(hook_env, "_guard_swarm_brain", lambda: calls.append("guard"))
    monkeypatch.setattr(brain_routes, "apply", lambda environ: calls.append(("apply", environ is hook_env.os.environ)))
    hook_env._route_brain()
    assert calls == ["guard", ("apply", True)]


@pytest.mark.parametrize("case", ["a", "b", "c"])
def test_package_cases_match_their_committed_evidence(case):
    first, second = sv2_gat01_cases.run_case(case), sv2_gat01_cases.run_case(case)
    assert first == second
    assert first["state"] == "passed", json.dumps(first, indent=2, sort_keys=True)
    path = EVIDENCE / f"{case}-result.json"
    committed = json.loads(path.read_text(encoding="utf-8")) if path.exists() else None
    assert committed == first, json.dumps(first, indent=2, sort_keys=True)


def test_a_failing_case_keeps_its_reproduction(monkeypatch):
    def failing(inputs, root):
        assert root is None

    monkeypatch.setitem(sv2_gat01_cases.CASES, "c", failing)
    record = sv2_gat01_cases.run_case("c")
    assert record["state"] == "failed" and "observed" not in record
    assert record["reproduce"] == {
        "fixture": "tests/fixtures/swarm_v2/brain-routes.json",
        "case": "c",
        "line": failing.__code__.co_firstlineno + 1,
        "assertion": "assert root is None",
    }


def test_the_package_result_names_the_case_records_and_states():
    manifest = json.loads((EVIDENCE / "manifest.json").read_text(encoding="utf-8"))
    result = json.loads((EVIDENCE / "result.json").read_text(encoding="utf-8"))
    for name, value in sv2_gat01_cases.run_case("a")["input_sha256"].items():
        assert manifest["inputs"][f"tests/fixtures/swarm_v2/{name}"] == value
    assert manifest["cases"] == ["T-SV2-GAT-01-A", "T-SV2-GAT-01-B", "T-SV2-GAT-01-C"]
    assert result["package"] == "SV2-GAT-01"
    assert result["package_complete"] is False
    assert set(result["states"]) == {"observed", "accepted", "committed", "externally_verified"}
    assert set(result["metrics"]) == {brain_routes.FAILURES}
    for case in "abc":
        assert (EVIDENCE.parents[1] / result["cases"][case]).exists()


def test_the_home_falls_back_to_the_user_home_without_any_variable():
    assert brain_routes.home({}) == Path.home() / ".agentihooks"


def test_the_legacy_path_drops_an_inherited_receipt(tmp_path):
    environ = {"AGENTIHOOKS_HOME": str(tmp_path), brain_routes.RECEIPT: json.dumps({"status": "routed"})}
    assert brain_routes.apply(environ) is None
    assert environ == {"AGENTIHOOKS_HOME": str(tmp_path)}
    assert brain_routes.remember(environ, "s1") is None


def test_a_changed_route_at_the_same_generation_still_invalidates(home, inputs):
    first = home.environ()
    brain_routes.apply(first)
    brain_routes.remember(first, "s1")
    _routes(home, inputs, routes={"personal": {"api": PERSONAL, "token_env": "BRAIN_OTHER_TOKEN"}})
    second = home.environ(BRAIN_OTHER_TOKEN="fx2")
    brain_routes.apply(second)
    assert brain_routes.remember(second, "s1") == "invalidated"
    assert _remembered(second) == json.loads(second[brain_routes.RECEIPT])


def test_brain_status_reports_the_route_resolution_failures(home, inputs, monkeypatch):
    from hooks.connectors import brain, host

    brain_routes.apply(home.environ(**inputs["repository_override"]))
    brain_routes.apply(home.environ(**{brain_routes.VARIABLE: "attacker"}))
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(home.agentihooks))
    monkeypatch.setattr(host, "status", lambda caller, name: {"loaded": True})
    status = brain.status(host.Caller(None, "", "", "claude"))
    assert status["loaded"] is True
    assert status[brain_routes.FAILURES] == 2
