"""Tests for the enforcement injection system."""

import json
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest


def _git(*args: str, cwd) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


@pytest.fixture(autouse=True)
def _clean_enforcement(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Redirect enforcement state files to tmp dir; disable bundle/profile loading by default."""
    from hooks.context import enforcement

    monkeypatch.setattr(enforcement, "_store_path", lambda: tmp_path / "enforcements.json")
    monkeypatch.setattr(enforcement, "_counter_path", lambda: tmp_path / "enforcement_counters.json")
    monkeypatch.setattr(enforcement, "_delivery_path", lambda: tmp_path / "enforcement_delivery_state.json")
    monkeypatch.setattr(enforcement, "_get_bundle_path", lambda: None)
    monkeypatch.setattr(enforcement, "_get_active_profile", lambda: None)


@pytest.fixture()
def bundle_dir(tmp_path):
    """Create a tmp bundle with enforcements.json + profile enforcements."""
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    (bundle / "enforcements.json").write_text(
        json.dumps({"enforcements": [{"id": "b-1", "message": "bundle msg", "cadence": 3, "tag": ""}]})
    )
    profile_dir = bundle / "profiles" / "testprofile"
    profile_dir.mkdir(parents=True)
    (profile_dir / "enforcements.json").write_text(
        json.dumps({"enforcements": [{"id": "p-1", "message": "profile msg", "cadence": 4, "tag": "doctrine"}]})
    )
    return bundle


@pytest.fixture
def local_repo(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    _git("init", "-q", cwd=root)
    return root


class TestCRUD:
    def test_add_returns_id(self):
        from hooks.context.enforcement import add_enforcement, list_enforcements

        eid = add_enforcement("no patches", 5)
        assert eid is not None
        entries = list_enforcements()
        assert len(entries) == 1
        assert entries[0]["message"] == "no patches"
        assert entries[0]["type"] == "message"
        assert entries[0]["cadence"] == 5
        assert entries[0]["id"] == eid

    def test_add_rejects_empty(self):
        from hooks.context.enforcement import add_enforcement

        assert add_enforcement("", 5) is None
        assert add_enforcement("   ", 5) is None

    def test_add_rejects_invalid_cadence(self):
        from hooks.context.enforcement import add_enforcement

        assert add_enforcement("msg", 0) is None
        assert add_enforcement("msg", -1) is None

    def test_clear_by_id(self):
        from hooks.context.enforcement import add_enforcement, clear_enforcement, list_enforcements

        eid1 = add_enforcement("a", 5)
        add_enforcement("b", 3)
        removed = clear_enforcement(enforcement_id=eid1)
        assert removed == 1
        entries = list_enforcements()
        assert len(entries) == 1
        assert entries[0]["message"] == "b"

    def test_clear_by_tag(self):
        from hooks.context.enforcement import add_enforcement, clear_enforcement, list_enforcements

        add_enforcement("a", 5, tag="rule")
        add_enforcement("b", 3, tag="rule")
        add_enforcement("c", 2, tag="other")
        removed = clear_enforcement(tag="rule")
        assert removed == 2
        entries = list_enforcements()
        assert len(entries) == 1
        assert entries[0]["tag"] == "other"

    def test_clear_all(self):
        from hooks.context.enforcement import add_enforcement, clear_enforcement, list_enforcements

        add_enforcement("a", 5)
        add_enforcement("b", 3)
        removed = clear_enforcement()
        assert removed == 2
        assert list_enforcements() == []


class TestCounter:
    def test_increment_per_session(self):
        from hooks.context.enforcement import increment_and_get_count

        assert increment_and_get_count("sess-A") == 1
        assert increment_and_get_count("sess-A") == 2
        assert increment_and_get_count("sess-B") == 1
        assert increment_and_get_count("sess-A") == 3

    def test_reset_session(self):
        from hooks.context.enforcement import increment_and_get_count, reset_session_counter

        increment_and_get_count("sess-X")
        increment_and_get_count("sess-X")
        reset_session_counter("sess-X")
        assert increment_and_get_count("sess-X") == 1


class TestPretoolEntry:
    def test_returns_none_when_no_enforcements(self):
        from hooks.context.enforcement import get_pretool_enforcements

        with patch("hooks.context.enforcement.ENFORCEMENT_INJECTION_ENABLED", True):
            for _ in range(10):
                assert get_pretool_enforcements("sess-1") is None

    def test_tells_a_rule_once_and_never_on_a_cadence(self) -> None:
        from hooks.context.enforcement import add_enforcement, get_pretool_enforcements

        add_enforcement("no patches — code only", 3)
        with patch("hooks.context.enforcement.ENFORCEMENT_INJECTION_ENABLED", True):
            first = get_pretool_enforcements("sess-1")
            assert first is not None
            assert "no patches — code only" in first
            assert "ENFORCEMENT" in first
            assert "IMPORTANT" in first
            assert [get_pretool_enforcements("sess-1") for _ in range(6)] == [None] * 6

    def test_disabled_returns_none(self):
        from hooks.context.enforcement import add_enforcement, get_pretool_enforcements

        add_enforcement("msg", 1)
        with patch("hooks.context.enforcement.ENFORCEMENT_INJECTION_ENABLED", False):
            assert get_pretool_enforcements("sess-1") is None

    def test_never_advances_the_tool_call_counter(self) -> None:
        from hooks.context.enforcement import add_enforcement, get_pretool_enforcements

        add_enforcement("shared counter", 10)
        with (
            patch("hooks.context.enforcement.ENFORCEMENT_INJECTION_ENABLED", True),
            patch("hooks.context.enforcement.increment_and_get_count") as increment,
        ):
            context = get_pretool_enforcements("sess-1")
        increment.assert_not_called()
        assert "shared counter" in context


class TestSessionStartEntry:
    def test_injects_every_enforcement_without_advancing_counter(self):
        from hooks.context.enforcement import (
            add_enforcement,
            get_session_start_enforcements,
            increment_and_get_count,
        )

        add_enforcement("first rule", 3)
        add_enforcement("second rule", 7)
        assert increment_and_get_count("session-start") == 1
        context = get_session_start_enforcements("session-start")
        assert context is not None
        assert "first rule" in context
        assert "second rule" in context
        assert increment_and_get_count("session-start") == 2

    def test_session_start_renders_one_compact_digest(self):
        from hooks.context.enforcement import add_enforcement, get_session_start_enforcements

        first = add_enforcement("first rule", 3, "doctrine")
        second = add_enforcement("second rule", 7)
        context = get_session_start_enforcements("session-start")
        assert context.count("=== ENFORCEMENT") == 1
        assert context.splitlines()[0] == "=== ENFORCEMENTS [IMPORTANT] ==="
        assert "Cadence:" not in context
        assert f"{first}: first rule" in context.splitlines()
        assert f"{second}: second rule" in context.splitlines()

    def test_session_start_digest_names_a_rule_file_above_its_body(self, tmp_path):
        from hooks.context.enforcement import add_enforcement, get_session_start_enforcements

        rule = tmp_path / "rule.md"
        rule.write_text("# Rule\n\nFirst version.\n")
        enforcement_id = add_enforcement("", 4, enforcement_type="rule", path=rule)
        context = get_session_start_enforcements("session-start")
        assert f"{enforcement_id} (rule {rule.resolve()}):\n# Rule\n\nFirst version.\n" in context

    def test_drumbeat_banner_still_names_a_rule_file(self, tmp_path):
        from hooks.context.enforcement import add_enforcement, format_enforcement_banner, list_enforcements

        rule = tmp_path / "rule.md"
        rule.write_text("# Rule\n")
        add_enforcement("", 4, enforcement_type="rule", path=rule)
        assert f"Type: rule\nPath: {rule.resolve()}\n" in format_enforcement_banner(list_enforcements()[0])

    def test_disabled_returns_none(self):
        from hooks.context.enforcement import add_enforcement, get_session_start_enforcements

        add_enforcement("rule", 3)
        with patch("hooks.context.enforcement.ENFORCEMENT_INJECTION_ENABLED", False):
            assert get_session_start_enforcements("session-start") is None

    def test_session_start_delivers_each_id_once(self):
        from hooks.context.enforcement import add_enforcement, get_session_start_enforcements

        add_enforcement("initial rule", 10)
        first = get_session_start_enforcements("session-start")
        assert first is not None
        assert "initial rule" in first
        assert get_session_start_enforcements("session-start") is None

    def test_new_rule_uses_next_prompt_then_waits_for_cadence(self):
        from hooks.context.enforcement import (
            add_enforcement,
            get_pretool_enforcements,
            get_session_start_enforcements,
            get_user_prompt_enforcements,
        )

        add_enforcement("initial rule", 10)
        assert get_session_start_enforcements("running") is not None
        add_enforcement("new rule", 10)
        prompt = get_user_prompt_enforcements("running")
        assert prompt is not None
        assert "new rule" in prompt
        assert "initial rule" not in prompt
        assert get_user_prompt_enforcements("running") is None
        assert get_pretool_enforcements("running") is None

    def test_codex_posttool_claims_first_delivery(self):
        from hooks.context.enforcement import (
            add_enforcement,
            get_posttool_enforcements,
            get_pretool_enforcements,
            get_user_prompt_enforcements,
        )

        add_enforcement("new rule", 10)
        pretool = get_pretool_enforcements("codex-running", claim_unseen=False)
        assert pretool is not None
        assert "new rule" in pretool
        posttool = get_posttool_enforcements("codex-running")
        assert posttool is not None
        assert "new rule" in posttool
        assert get_user_prompt_enforcements("codex-running") is None


class TestBannerFormat:
    def test_banner_contains_required_fields(self) -> None:
        from hooks.context.enforcement import format_enforcement_banner

        msg = {"id": "abc12345", "message": "do not patch", "cadence": 5, "tag": "no-patch"}
        banner = format_enforcement_banner(msg)
        assert "ENFORCEMENT" in banner
        assert "IMPORTANT" in banner
        assert "abc12345" in banner
        assert "do not patch" in banner
        assert "no-patch" in banner
        assert "Cadence" not in banner
        assert "tool calls" not in banner

    def test_banner_omits_empty_tag(self):
        from hooks.context.enforcement import format_enforcement_banner

        msg = {"id": "x", "message": "m", "cadence": 1, "tag": ""}
        banner = format_enforcement_banner(msg)
        assert "Tag:" not in banner

    def test_rule_banner_reads_complete_current_file(self, tmp_path):
        from hooks.context.enforcement import add_enforcement, format_enforcement_banner, list_enforcements

        rule = tmp_path / "rule.md"
        rule.write_text("# Rule\n\nFirst version.\n")
        enforcement_id = add_enforcement("", 4, enforcement_type="rule", path=rule)
        entry = list_enforcements()[0]
        assert entry["id"] == enforcement_id
        assert entry["type"] == "rule"
        assert entry["path"] == str(rule.resolve())
        assert "# Rule\n\nFirst version.\n" in format_enforcement_banner(entry)

        rule.write_text("# Rule\n\nSecond version.\nFull file.\n")
        banner = format_enforcement_banner(entry)
        assert "Second version.\nFull file." in banner
        assert "First version." not in banner

    def test_rule_rejects_missing_and_credential_paths(self, tmp_path):
        from hooks.context.enforcement import add_enforcement

        with pytest.raises(ValueError, match="does not exist"):
            add_enforcement("", 5, enforcement_type="rule", path=tmp_path / "missing.md")
        credential = tmp_path / ".env"
        credential.write_text("EXAMPLE=placeholder")
        with pytest.raises(ValueError, match="credential files"):
            add_enforcement("", 5, enforcement_type="rule", path=credential)


@pytest.mark.parametrize(
    ("target", "home_var", "wrapped"),
    [("claude", "CLAUDE_CONFIG_DIR", False), ("codex", "CODEX_HOME", True), ("copilot", "COPILOT_HOME", False)],
)
def test_stamped_overlay_enforcement_is_told_once(
    bundle_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, target: str, home_var: str, wrapped: bool
) -> None:
    from hooks.context import enforcement, profile_chain

    overlay = bundle_dir / "profiles" / "tuner"
    overlay.mkdir()
    (overlay / "enforcements.json").write_text(
        json.dumps({"enforcements": [{"id": "tuner-rule", "message": "measure each tuning change", "cadence": 3}]})
    )
    home = tmp_path / "session-home"
    home.mkdir()
    stamp = {"overlays": ["tuner"]}
    (home / profile_chain.RENDER_STAMP).write_text(json.dumps({"render": stamp} if wrapped else stamp))
    monkeypatch.setenv("AGENTIHOOKS_TARGET", target)
    monkeypatch.setenv(home_var, str(home))
    with (
        patch("hooks.context.enforcement._get_bundle_path", return_value=bundle_dir),
        patch("hooks.context.enforcement._get_active_profile", return_value="testprofile"),
        patch("hooks.context.enforcement.ENFORCEMENT_INJECTION_ENABLED", True),
    ):
        first = enforcement.get_pretool_enforcements("overlay-session")
        assert first is not None
        assert "measure each tuning change" in first
        assert [enforcement.get_pretool_enforcements("overlay-session") for _ in range(3)] == [None] * 3
        (home / profile_chain.RENDER_STAMP).write_text(json.dumps({"overlays": []}))
        plain = enforcement.get_pretool_enforcements("plain-session")
        assert "measure each tuning change" not in (plain or "")
        (home / profile_chain.RENDER_STAMP).unlink()
        missing = enforcement.get_pretool_enforcements("missing-stamp-session")
        assert "measure each tuning change" not in (missing or "")


@pytest.mark.parametrize(
    ("overlays", "winner"), [(["brain", "tuner", "auditor"], "auditor"), (["brain", "auditor", "tuner"], "tuner")]
)
def test_stamped_overlays_override_enforcements_in_render_order(bundle_dir, tmp_path, monkeypatch, overlays, winner):
    from hooks.context.enforcement import load_all_enforcements
    from hooks.context.profile_chain import RENDER_STAMP

    (bundle_dir / "profiles" / "testprofile" / "profile.yml").write_text("allowedOverlays: [brain]\n")
    linked = tmp_path / "brain"
    linked.mkdir()
    for name, root in (
        ("brain", linked),
        ("tuner", bundle_dir / "profiles" / "tuner"),
        ("auditor", bundle_dir / "profiles" / "auditor"),
    ):
        root.mkdir(exist_ok=True)
        (root / "enforcements.json").write_text(
            json.dumps({"enforcements": [{"id": "p-1", "message": name, "cadence": 3}]})
        )
    home = tmp_path / "session-home"
    home.mkdir()
    (home / RENDER_STAMP).write_text(json.dumps({"overlays": overlays}))
    monkeypatch.setenv("AGENTIHOOKS_TARGET", "claude")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home))
    with (
        patch("hooks.context.enforcement._get_bundle_path", return_value=bundle_dir),
        patch("hooks.context.enforcement._get_active_profile", return_value="testprofile"),
        patch("hooks.context.enforcement._get_linked_profiles", return_value={"brain": linked}),
    ):
        entries = load_all_enforcements()
    assert [(entry["id"], entry["message"], entry["source"]) for entry in entries] == [
        ("b-1", "bundle msg", "bundle"),
        ("p-1", winner, "profile"),
    ]


def test_shared_login_enforcements_use_each_holders_overlay(bundle_dir, tmp_path, monkeypatch):
    from hooks.context import enforcement, profile_chain
    from scripts import master_claude_login as login

    home = tmp_path / "login" / "claude"
    home.mkdir(parents=True)
    (home / profile_chain.RENDER_STAMP).write_text(json.dumps({"chain": ["testprofile", "rig"], "overlays": ["rig"]}))
    records = {}
    for slug in ("rig", "doctor"):
        overlay = bundle_dir / "profiles" / slug
        overlay.mkdir()
        (overlay / "enforcements.json").write_text(
            json.dumps({"enforcements": [{"id": "holder-rule", "message": f"{slug} holder rule", "cadence": 1}]})
        )
        records[f"master@{slug}-1"] = {"chain": ["testprofile", slug], "overlays": [slug]}
    (home.parent / login.RENDERS).write_text(json.dumps(records))
    monkeypatch.setenv("AGENTIHOOKS_TARGET", "claude")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home))
    monkeypatch.setattr(enforcement, "_get_bundle_path", lambda: bundle_dir)
    monkeypatch.setattr(enforcement, "_get_active_profile", lambda: "testprofile")
    monkeypatch.setattr(enforcement, "ENFORCEMENT_INJECTION_ENABLED", True)
    for slug, other in (("doctor", "rig"), ("rig", "doctor")):
        monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", f"master@{slug}-1")
        found = enforcement.get_pretool_enforcements(f"{slug}-holder")
        assert f"{slug} holder rule" in (found or "")
        assert f"{other} holder rule" not in (found or "")


class TestThreeSourceMerge:
    def test_bundle_only(self, bundle_dir):
        from hooks.context.enforcement import load_all_enforcements

        with (
            patch("hooks.context.enforcement._get_bundle_path", return_value=bundle_dir),
            patch("hooks.context.enforcement._get_active_profile", return_value=None),
        ):
            entries = load_all_enforcements()
            assert len(entries) == 1
            assert entries[0]["id"] == "b-1"
            assert entries[0]["source"] == "bundle"

    def test_profile_only(self, bundle_dir):
        from hooks.context.enforcement import load_all_enforcements

        empty_bundle = bundle_dir / "enforcements.json"
        empty_bundle.write_text(json.dumps({"enforcements": []}))
        with (
            patch("hooks.context.enforcement._get_bundle_path", return_value=bundle_dir),
            patch("hooks.context.enforcement._get_active_profile", return_value="testprofile"),
        ):
            entries = load_all_enforcements()
            assert len(entries) == 1
            assert entries[0]["id"] == "p-1"
            assert entries[0]["source"] == "profile"

    def test_runtime_only(self):
        from hooks.context.enforcement import add_enforcement, load_all_enforcements

        add_enforcement("runtime msg", 2)
        entries = load_all_enforcements()
        assert len(entries) == 1
        assert entries[0]["source"] == "runtime"

    def test_all_three_sources(self, bundle_dir):
        from hooks.context.enforcement import add_enforcement, load_all_enforcements

        add_enforcement("runtime msg", 2)
        with (
            patch("hooks.context.enforcement._get_bundle_path", return_value=bundle_dir),
            patch("hooks.context.enforcement._get_active_profile", return_value="testprofile"),
        ):
            entries = load_all_enforcements()
            sources = {e["source"] for e in entries}
            assert sources == {"bundle", "profile", "runtime"}
            assert len(entries) == 3

    def test_id_collision_runtime_wins(self, bundle_dir):
        from hooks.context.enforcement import load_all_enforcements

        (bundle_dir / "enforcements.json").write_text(
            json.dumps({"enforcements": [{"id": "clash", "message": "from bundle", "cadence": 5, "tag": ""}]})
        )
        profile_dir = bundle_dir / "profiles" / "testprofile"
        (profile_dir / "enforcements.json").write_text(
            json.dumps({"enforcements": [{"id": "clash", "message": "from profile", "cadence": 5, "tag": ""}]})
        )
        # Runtime also has same id — write directly to store
        from hooks.context.enforcement import _save_store

        _save_store([{"id": "clash", "message": "from runtime", "cadence": 5, "tag": ""}])

        with (
            patch("hooks.context.enforcement._get_bundle_path", return_value=bundle_dir),
            patch("hooks.context.enforcement._get_active_profile", return_value="testprofile"),
        ):
            entries = load_all_enforcements()
            assert len(entries) == 1
            assert entries[0]["message"] == "from runtime"
            assert entries[0]["source"] == "runtime"

    def test_id_collision_profile_wins_over_bundle(self, bundle_dir):
        from hooks.context.enforcement import load_all_enforcements

        (bundle_dir / "enforcements.json").write_text(
            json.dumps({"enforcements": [{"id": "clash", "message": "from bundle", "cadence": 5, "tag": ""}]})
        )
        profile_dir = bundle_dir / "profiles" / "testprofile"
        (profile_dir / "enforcements.json").write_text(
            json.dumps({"enforcements": [{"id": "clash", "message": "from profile", "cadence": 5, "tag": ""}]})
        )
        with (
            patch("hooks.context.enforcement._get_bundle_path", return_value=bundle_dir),
            patch("hooks.context.enforcement._get_active_profile", return_value="testprofile"),
        ):
            entries = load_all_enforcements()
            assert len(entries) == 1
            assert entries[0]["message"] == "from profile"
            assert entries[0]["source"] == "profile"

    def test_clear_only_touches_runtime(self, bundle_dir):
        from hooks.context.enforcement import add_enforcement, clear_enforcement, load_all_enforcements

        add_enforcement("runtime msg", 2)
        with (
            patch("hooks.context.enforcement._get_bundle_path", return_value=bundle_dir),
            patch("hooks.context.enforcement._get_active_profile", return_value="testprofile"),
        ):
            before = len(load_all_enforcements())
            clear_enforcement()
            after = load_all_enforcements()
            bundle_profile = [e for e in after if e["source"] in ("bundle", "profile")]
            runtime = [e for e in after if e["source"] == "runtime"]
            assert len(bundle_profile) == 2
            assert len(runtime) == 0
            assert len(after) == before - 1

    def test_linked_profile_enforcement_loads_from_active_chain(self, bundle_dir, tmp_path):
        from hooks.context.enforcement import load_all_enforcements

        linked = tmp_path / "brain"
        linked.mkdir()
        (linked / "enforcements.json").write_text(
            json.dumps(
                {
                    "enforcements": [
                        {
                            "id": "brain-usage",
                            "message": "use brain tools",
                            "cadence": 10,
                            "tag": "brain-usage",
                        }
                    ]
                }
            )
        )
        with (
            patch("hooks.context.enforcement._get_bundle_path", return_value=bundle_dir),
            patch("hooks.context.enforcement._get_active_profile", return_value="testprofile,brain"),
            patch("hooks.context.enforcement._get_linked_profiles", return_value={"brain": linked}),
        ):
            entries = load_all_enforcements()

        brain = next(entry for entry in entries if entry["id"] == "brain-usage")
        assert brain["source"] == "profile"
        assert brain["cadence"] == 10

    def test_overlay_declared_by_the_chain_loads_its_enforcements(self, bundle_dir, tmp_path):
        from hooks.context.enforcement import load_all_enforcements

        (bundle_dir / "profiles" / "testprofile" / "profile.yml").write_text(
            "name: testprofile\nallowedOverlays: [router, brain]\n"
        )
        role = bundle_dir / "profiles" / "testrole"
        role.mkdir()
        (role / "profile.yml").write_text("name: testrole\nextends: [testprofile]\n")
        linked = tmp_path / "brain"
        linked.mkdir()
        (linked / "enforcements.json").write_text(
            json.dumps({"enforcements": [{"id": "brain-usage", "message": "use brain tools", "cadence": 10}]})
        )
        with (
            patch("hooks.context.enforcement._get_bundle_path", return_value=bundle_dir),
            patch("hooks.context.enforcement._get_active_profile", return_value="testrole"),
            patch("hooks.context.enforcement._get_linked_profiles", return_value={"brain": linked}),
        ):
            entries = load_all_enforcements()

        assert {(e["id"], e["source"]) for e in entries} >= {("p-1", "profile"), ("brain-usage", "profile")}


class TestLocalEnforcement:
    def test_session_start_includes_global_and_project_local(self, local_repo):
        from hooks.context.enforcement import add_enforcement, get_session_start_enforcements

        add_enforcement("global rule", 5)
        add_enforcement("local rule", 10, local=True, cwd=local_repo)
        context = get_session_start_enforcements("local-session", local_repo)
        assert context is not None
        assert "global rule" in context
        assert "local rule" in context

    def test_set_creates_project_store(self, local_repo):
        from hooks.context.enforcement import add_enforcement, list_enforcements

        enforcement_id = add_enforcement("project rule", 10, tag="canary", local=True, cwd=local_repo)
        store = local_repo / ".agentihooks" / "enforcements.json"
        assert store.is_file()
        entries = list_enforcements(local=True, cwd=local_repo)
        assert entries == [
            {
                "id": enforcement_id,
                "type": "message",
                "message": "project rule",
                "cadence": 10,
                "tag": "canary",
                "created_at": entries[0]["created_at"],
                "ends_at": entries[0]["ends_at"],
                "source": "local",
                "store": str(store),
            }
        ]

    def test_list_and_clear_missing_store_do_not_create_it(self, local_repo):
        from hooks.context.enforcement import clear_enforcement, list_enforcements

        assert list_enforcements(local=True, cwd=local_repo) == []
        assert clear_enforcement(local=True, cwd=local_repo) == 0
        assert not (local_repo / ".agentihooks").exists()

    def test_local_clear_does_not_touch_runtime(self, local_repo):
        from hooks.context.enforcement import add_enforcement, clear_enforcement, list_enforcements

        add_enforcement("global", 5)
        add_enforcement("local", 10, local=True, cwd=local_repo)
        assert clear_enforcement(local=True, cwd=local_repo) == 1
        assert [entry["message"] for entry in list_enforcements()] == ["global"]
        assert list_enforcements(local=True, cwd=local_repo) == []

    def test_local_wins_id_collision(self, local_repo):
        from hooks.context.enforcement import _save_store, load_all_enforcements

        _save_store([{"id": "same", "message": "runtime", "cadence": 5, "tag": ""}])
        store = local_repo / ".agentihooks" / "enforcements.json"
        store.parent.mkdir()
        store.write_text(json.dumps({"enforcements": [{"id": "same", "message": "local", "cadence": 10, "tag": ""}]}))
        entries = load_all_enforcements(local_repo)
        assert len(entries) == 1
        assert entries[0]["message"] == "local"
        assert entries[0]["source"] == "local"

    def test_local_isolated_by_project(self, local_repo, tmp_path):
        from hooks.context.enforcement import add_enforcement, load_all_enforcements

        other = tmp_path / "other"
        other.mkdir()
        _git("init", "-q", cwd=other)
        add_enforcement("only here", 10, local=True, cwd=local_repo)
        assert [entry["message"] for entry in load_all_enforcements(local_repo)] == ["only here"]
        assert load_all_enforcements(other) == []

    def test_pretool_tells_local_once(self, local_repo: Path) -> None:
        from hooks.context.enforcement import (
            add_enforcement,
            get_posttool_enforcements,
            get_pretool_enforcements,
        )

        add_enforcement("tenth-call canary", 10, local=True, cwd=local_repo)
        with patch("hooks.context.enforcement.ENFORCEMENT_INJECTION_ENABLED", True):
            assert "tenth-call canary" in get_pretool_enforcements("local-session", local_repo)
            for _ in range(20):
                assert get_pretool_enforcements("local-session", local_repo) is None
                assert get_posttool_enforcements("local-session", local_repo) is None

    def test_local_requires_git_project(self, tmp_path):
        from hooks.context.enforcement import add_enforcement
        from hooks.context.project_resources import ProjectResourceError

        with pytest.raises(ProjectResourceError, match="not inside a Git project"):
            add_enforcement("no project", 5, local=True, cwd=tmp_path)


class TestMatcher:
    def _enabled(self):
        return patch("hooks.context.enforcement.ENFORCEMENT_INJECTION_ENABLED", True)

    def test_add_stores_normalized_matcher_and_rejects_invalid(self):
        from hooks.context.enforcement import add_enforcement, list_enforcements

        assert add_enforcement("git only", 3, matcher="Bash.GIT") is not None
        assert list_enforcements()[0]["matcher"] == "bash.git"
        assert add_enforcement("broken", 3, matcher="bad*token") is None

    def test_matched_entry_skips_session_start_and_prompt(self):
        from hooks.context.enforcement import (
            add_enforcement,
            get_session_start_enforcements,
            get_user_prompt_enforcements,
        )

        add_enforcement("kubectl reads only", 1, matcher="bash.kubectl")
        with self._enabled():
            assert get_session_start_enforcements("m-1") is None
            assert get_user_prompt_enforcements("m-1") is None

    def test_only_the_first_matching_call_is_told(self) -> None:
        from hooks.context.enforcement import add_enforcement, get_pretool_enforcements

        add_enforcement("kubectl reads only", 3, matcher="bash.kubectl")
        kubectl = {"command": "kubectl get po"}
        with self._enabled():
            assert get_pretool_enforcements("m-2", tool_name="Read", tool_input={}) is None
            assert get_pretool_enforcements("m-2", tool_name="Bash", tool_input={"command": "ls"}) is None
            fired = [
                get_pretool_enforcements("m-2", tool_name="Bash", tool_input=kubectl) is not None for _ in range(7)
            ]
        assert fired == [True, False, False, False, False, False, False]

    def test_global_entries_unchanged_beside_matched_ones(self) -> None:
        from hooks.context.enforcement import add_enforcement, get_pretool_enforcements

        add_enforcement("global rule", 2)
        add_enforcement("edit rule", 1, matcher="edit+write")
        with self._enabled():
            first = get_pretool_enforcements("m-3", tool_name="Read", tool_input={})
            second = get_pretool_enforcements("m-3", tool_name="Edit", tool_input={})
        assert "global rule" in first and "edit rule" not in first
        assert "global rule" not in second and "edit rule" in second
        assert "Matcher: edit+write" in second

    def test_codex_posttool_reads_the_pretool_count(self) -> None:
        from hooks.context.enforcement import add_enforcement, get_posttool_enforcements, get_pretool_enforcements

        add_enforcement("git rule", 2, matcher="bash.git")
        git = {"command": "git status"}
        with self._enabled():
            for expected in (True, False, False, False):
                get_pretool_enforcements("m-4", claim_unseen=False, tool_name="Bash", tool_input=git)
                banner = get_posttool_enforcements("m-4", tool_name="Bash", tool_input=git)
                assert ("git rule" in (banner or "")) is expected

    def test_invalid_matcher_in_file_is_skipped(self, bundle_dir):
        from hooks.context.enforcement import get_pretool_enforcements

        (bundle_dir / "enforcements.json").write_text(
            json.dumps({"enforcements": [{"id": "bad", "message": "never", "cadence": 1, "matcher": "a b"}]})
        )
        with (
            self._enabled(),
            patch("hooks.context.enforcement._get_bundle_path", return_value=bundle_dir),
        ):
            assert get_pretool_enforcements("m-5", tool_name="Bash", tool_input={}) is None

    def test_session_end_lets_a_matched_rule_be_told_again(self) -> None:
        from hooks.context.enforcement import add_enforcement, get_pretool_enforcements, reset_session_delivery

        add_enforcement("git rule", 2, matcher="bash")
        with self._enabled():
            assert "git rule" in (get_pretool_enforcements("m-6", tool_name="Bash", tool_input={}) or "")
            assert get_pretool_enforcements("m-6", tool_name="Bash", tool_input={}) is None
            reset_session_delivery("m-6")
            assert "git rule" in (get_pretool_enforcements("m-6", tool_name="Bash", tool_input={}) or "")


def _compact(session_id: str, monkeypatch: pytest.MonkeyPatch) -> None:
    from hooks import hook_manager

    monkeypatch.setattr(hook_manager, "_request_trace_flush", lambda payload, reason: None)
    hook_manager.on_pre_compact({"session_id": session_id})


class TestToldOnce:
    @pytest.mark.feature("enforcement-told-once")
    def test_a_rule_told_at_start_never_repeats_on_tool_calls_or_prompts(self) -> None:
        from hooks.context.enforcement import (
            add_enforcement,
            get_posttool_enforcements,
            get_pretool_enforcements,
            get_session_start_enforcements,
            get_user_prompt_enforcements,
        )

        add_enforcement("no live patches", 3)
        with patch("hooks.context.enforcement.ENFORCEMENT_INJECTION_ENABLED", True):
            assert "no live patches" in (get_session_start_enforcements("once") or "")
            later = []
            for _ in range(30):
                later.append(get_pretool_enforcements("once"))
                later.append(get_posttool_enforcements("once"))
                later.append(get_user_prompt_enforcements("once"))
        assert later == [None] * 90

    @pytest.mark.feature("enforcement-told-once")
    def test_each_compaction_tells_every_rule_once_more(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from hooks.context.enforcement import (
            add_enforcement,
            get_pretool_enforcements,
            get_session_start_enforcements,
            get_user_prompt_enforcements,
        )

        add_enforcement("no live patches", 3)
        with patch("hooks.context.enforcement.ENFORCEMENT_INJECTION_ENABLED", True):
            assert "no live patches" in (get_session_start_enforcements("compacted") or "")
            _compact("compacted", monkeypatch)
            assert "no live patches" in (get_session_start_enforcements("compacted") or "")
            assert [get_pretool_enforcements("compacted") for _ in range(6)] == [None] * 6
            _compact("compacted", monkeypatch)
            assert "no live patches" in (get_user_prompt_enforcements("compacted") or "")
            assert get_session_start_enforcements("compacted") is None
            assert [get_pretool_enforcements("compacted") for _ in range(6)] == [None] * 6

    @pytest.mark.feature("enforcement-told-once")
    def test_a_matcher_rule_is_told_on_its_first_match_and_once_after_compaction(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from hooks.context.enforcement import add_enforcement, get_pretool_enforcements

        add_enforcement("kubectl reads only", 1, matcher="bash.kubectl")
        kubectl = {"command": "kubectl get po"}
        with patch("hooks.context.enforcement.ENFORCEMENT_INJECTION_ENABLED", True):
            assert get_pretool_enforcements("matched", tool_name="Read", tool_input={}) is None
            before = [
                get_pretool_enforcements("matched", tool_name="Bash", tool_input=kubectl) is not None for _ in range(5)
            ]
            _compact("matched", monkeypatch)
            assert get_pretool_enforcements("matched", tool_name="Read", tool_input={}) is None
            after = [
                get_pretool_enforcements("matched", tool_name="Bash", tool_input=kubectl) is not None for _ in range(3)
            ]
        assert before == [True, False, False, False, False]
        assert after == [True, False, False]

    @pytest.mark.feature("enforcement-told-once")
    def test_a_sub_agent_is_told_its_enforcements_once_at_its_start(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from hooks import common, hook_manager
        from hooks.context.enforcement import add_enforcement, get_pretool_enforcements, inject_at_start

        told: list[str] = []
        monkeypatch.setattr(common, "inject_context", lambda content, **kwargs: told.append(content))
        add_enforcement("no live patches", 3)
        with patch("hooks.context.enforcement.ENFORCEMENT_INJECTION_ENABLED", True):
            inject_at_start({"session_id": "parent"})
            with patch("hooks.context.enforcement.inject_at_start") as started:
                hook_manager.on_subagent_start({"session_id": "parent", "agent_id": "helper"})
            started.assert_called_once_with({"session_id": "parent", "agent_id": "helper"})
            inject_at_start({"session_id": "parent", "agent_id": "helper"})
            assert get_pretool_enforcements("parent", agent_id="helper") is None
            assert get_pretool_enforcements("parent") is None
        assert len(told) == 2
        assert all("no live patches" in context for context in told)

    @pytest.mark.feature("enforcement-told-once")
    def test_a_stopping_sub_agent_forgets_only_its_own_told_ids(self) -> None:
        from hooks import hook_manager
        from hooks.context.enforcement import (
            _load_delivery_state,
            add_enforcement,
            forget_sub_agent,
            get_session_start_enforcements,
        )

        add_enforcement("no live patches", 3)
        with patch("hooks.context.enforcement.ENFORCEMENT_INJECTION_ENABLED", True):
            get_session_start_enforcements("parent")
            get_session_start_enforcements("parent", agent_id="helper")
            get_session_start_enforcements("parent", agent_id="other")
            with patch("hooks.context.enforcement.forget_sub_agent") as forget:
                hook_manager.on_subagent_stop({"session_id": "parent", "agent_id": "helper"})
            forget.assert_called_once_with({"session_id": "parent", "agent_id": "helper"})
            forget_sub_agent({"session_id": "parent", "agent_id": "helper"})
            forget_sub_agent({"session_id": "parent"})
        assert set(_load_delivery_state()) == {"parent", "parent/other"}

    @pytest.mark.feature("enforcement-told-once")
    def test_session_end_forgets_the_session_and_every_sub_agent_of_it(self) -> None:
        from hooks.context.enforcement import (
            _load_delivery_state,
            add_enforcement,
            get_session_start_enforcements,
            reset_session_delivery,
        )

        add_enforcement("no live patches", 3)
        with patch("hooks.context.enforcement.ENFORCEMENT_INJECTION_ENABLED", True):
            for session_id, agent_id in (
                ("ending", ""),
                ("ending", "a"),
                ("ending", "b"),
                ("ending-2", ""),
                ("kept", "a"),
            ):
                get_session_start_enforcements(session_id, agent_id=agent_id)
            reset_session_delivery("ending", with_agents=True)
        assert set(_load_delivery_state()) == {"ending-2", "kept/a"}

    @pytest.mark.feature("enforcement-told-once")
    def test_a_parent_stays_told_through_many_sub_agent_starts_and_stops(self) -> None:
        from hooks.context.enforcement import (
            _SESSION_KEEP,
            add_enforcement,
            forget_sub_agent,
            get_pretool_enforcements,
            get_session_start_enforcements,
        )

        add_enforcement("no live patches", 3)
        with patch("hooks.context.enforcement.ENFORCEMENT_INJECTION_ENABLED", True):
            assert get_session_start_enforcements("long-lived") is not None
            for n in range(_SESSION_KEEP + 10):
                assert get_session_start_enforcements("long-lived", agent_id=f"agent-{n}") is not None
                forget_sub_agent({"session_id": "long-lived", "agent_id": f"agent-{n}"})
            assert get_pretool_enforcements("long-lived") is None

    @pytest.mark.feature("enforcement-told-once")
    def test_a_compact_start_without_a_pre_compact_tells_every_rule_once_more(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from hooks import common
        from hooks.context.enforcement import add_enforcement, get_pretool_enforcements, inject_at_start

        told: list[str] = []
        monkeypatch.setattr(common, "inject_context", lambda content, **kwargs: told.append(content))
        add_enforcement("no live patches", 3)
        with patch("hooks.context.enforcement.ENFORCEMENT_INJECTION_ENABLED", True):
            inject_at_start({"session_id": "no-pre-compact", "source": "startup"})
            inject_at_start({"session_id": "no-pre-compact", "source": "resume"})
            inject_at_start({"session_id": "no-pre-compact", "source": "compact"})
            assert get_pretool_enforcements("no-pre-compact") is None
        assert len(told) == 2

    @pytest.mark.feature("enforcement-told-once")
    def test_a_banner_the_budget_left_out_is_told_on_the_next_call(self) -> None:
        from hooks.context.enforcement import add_enforcement, claim_told, pretool_blocks

        add_enforcement("first rule", 3)
        add_enforcement("second rule", 3)
        payload = {"session_id": "budget", "tool_name": "Read", "tool_input": {}}
        with patch("hooks.context.enforcement.ENFORCEMENT_INJECTION_ENABLED", True):
            [(kind, banners)] = pretool_blocks(payload, "budget", "Read")
            assert kind == "enforcement"
            first = banners.split("\n\n")[0]
            claim_told(payload, "budget", "Read", "")
            assert pretool_blocks(payload, "budget", "Read") == [(kind, banners)]
            claim_told(payload, "budget", "Read", first + "\n[context budget: shortened enforcement]")
            [(_, rest)] = pretool_blocks(payload, "budget", "Read")
            claim_told(payload, "budget", "Read", rest)
            assert pretool_blocks(payload, "budget", "Read") == []
        assert first not in rest
        assert ("first rule" in first) != ("first rule" in rest)


class TestResume:
    @pytest.fixture(autouse=True)
    def told(self, monkeypatch: pytest.MonkeyPatch) -> list[str]:
        from hooks import common

        told: list[str] = []
        monkeypatch.setattr(common, "inject_context", lambda content, **kwargs: told.append(content))
        monkeypatch.setattr("hooks.context.enforcement.ENFORCEMENT_INJECTION_ENABLED", True)
        monkeypatch.setenv("AGENTIHOOKS_TARGET", "claude")
        return told

    @staticmethod
    def _end_and_start(source: str, session_id: str = "back") -> None:
        from hooks.context.enforcement import inject_at_start, reset_session_delivery

        reset_session_delivery(session_id, with_agents=True)
        inject_at_start({"session_id": session_id, "source": source})

    @pytest.mark.feature("enforcement-told-once")
    def test_a_resume_after_the_session_ended_tells_nothing_it_still_holds(self, told: list[str]) -> None:
        from hooks.context.enforcement import add_enforcement, get_pretool_enforcements, inject_at_start

        add_enforcement("no live patches", 3)
        inject_at_start({"session_id": "back", "source": "startup"})
        self._end_and_start("resume")
        self._end_and_start("resume")
        assert len(told) == 1
        assert get_pretool_enforcements("back") is None

    @pytest.mark.feature("enforcement-told-once")
    def test_a_resume_tells_a_new_and_an_edited_rule_only(self, told: list[str], tmp_path: Path) -> None:
        from hooks.context.enforcement import add_enforcement, inject_at_start

        rule = tmp_path / "rule.md"
        rule.write_text("First version.\n")
        add_enforcement("", 4, enforcement_type="rule", path=rule)
        add_enforcement("no live patches", 3)
        inject_at_start({"session_id": "back", "source": "startup"})
        rule.write_text("Second version.\n")
        add_enforcement("ask nobody", 3)
        self._end_and_start("resume")
        assert "Second version." in told[1] and "ask nobody" in told[1]
        assert "no live patches" not in told[1]
        self._end_and_start("resume")
        assert len(told) == 2

    @pytest.mark.parametrize("source", ["startup", "clear", "compact"])
    @pytest.mark.feature("enforcement-told-once")
    def test_any_other_start_tells_every_rule(self, told: list[str], source: str) -> None:
        from hooks.context.enforcement import add_enforcement, inject_at_start

        add_enforcement("no live patches", 3)
        inject_at_start({"session_id": "back", "source": "startup"})
        self._end_and_start(source)
        assert len(told) == 2

    @pytest.mark.feature("enforcement-told-once")
    def test_a_compaction_forgets_what_a_resume_could_bring_back(
        self, told: list[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from hooks.context.enforcement import add_enforcement, inject_at_start

        add_enforcement("no live patches", 3)
        inject_at_start({"session_id": "back", "source": "startup"})
        _compact("back", monkeypatch)
        self._end_and_start("resume")
        assert len(told) == 2

    @pytest.mark.feature("enforcement-told-once")
    def test_a_cleared_session_brings_back_only_what_it_was_told_since(self, told: list[str]) -> None:
        from hooks.context.enforcement import add_enforcement, get_pretool_enforcements, inject_at_start

        add_enforcement("watch the pipeline", 3, matcher="bash.git")
        call = {"tool_name": "Bash", "tool_input": {"command": "git push"}}
        inject_at_start({"session_id": "back", "source": "startup"})
        assert "watch the pipeline" in (get_pretool_enforcements("back", **call) or "")
        self._end_and_start("resume")
        assert get_pretool_enforcements("back", **call) is None
        self._end_and_start("clear")
        self._end_and_start("resume")
        assert "watch the pipeline" in (get_pretool_enforcements("back", **call) or "")

    @pytest.mark.feature("enforcement-told-once")
    def test_a_sub_agent_start_keeps_what_its_parent_can_bring_back(self, told: list[str]) -> None:
        from hooks.context.enforcement import add_enforcement, inject_at_start

        add_enforcement("no live patches", 3)
        inject_at_start({"session_id": "back", "source": "startup"})
        inject_at_start({"session_id": "back", "agent_id": "helper"})
        self._end_and_start("resume")
        assert len(told) == 2

    @pytest.mark.feature("enforcement-told-once")
    def test_a_resume_that_cannot_read_what_was_told_tells_every_rule(
        self, told: list[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from hooks.context import enforcement

        def broken(cwd: str) -> list[dict[str, str]]:
            raise RuntimeError("no home")

        enforcement.add_enforcement("no live patches", 3)
        enforcement.inject_at_start({"session_id": "back", "source": "startup"})
        monkeypatch.setattr(enforcement, "_tool_entries", broken)
        self._end_and_start("resume")
        assert len(told) == 2

    @pytest.mark.feature("enforcement-told-once")
    def test_a_resume_never_reads_the_record_of_another_session(self, told: list[str]) -> None:
        from hooks.context.enforcement import add_enforcement, inject_at_start

        add_enforcement("no live patches", 3)
        inject_at_start({"session_id": "back", "source": "startup"})
        self._end_and_start("resume", "other")
        assert len(told) == 2

    @pytest.mark.parametrize("target", ["codex", "copilot"])
    @pytest.mark.feature("enforcement-told-once")
    def test_a_harness_not_seen_to_keep_hook_text_on_resume_is_told_again(
        self, told: list[str], target: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from hooks.context.enforcement import add_enforcement, inject_at_start

        monkeypatch.setenv("AGENTIHOOKS_TARGET", target)
        add_enforcement("no live patches", 3)
        inject_at_start({"session_id": "back", "source": "startup"})
        self._end_and_start("resume")
        assert len(told) == 2
