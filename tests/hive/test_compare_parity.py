import json
import time
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from scripts import openbao_kv
from scripts.hive import cli, config, join, registry
from scripts.swarm import store

pytestmark = pytest.mark.unit
FEATURE = "hive-compare-like-for-like"
REPO = "github.com/owner/fleet"
PERSONAL = "github.com/owner/personal"


@pytest.fixture
def redis() -> Any:
    import fakeredis

    return fakeredis.FakeRedis(server=fakeredis.FakeServer(), decode_responses=True)


@pytest.fixture(autouse=True)
def isolated(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.hive import config_probes

    monkeypatch.setattr(config, "_deps", lambda: [])
    monkeypatch.setattr(openbao_kv, "from_env", lambda environ: None)
    monkeypatch.setattr(
        config_probes,
        "sections",
        lambda environ: {section: ["scheduler=ready"] if section == "crons" else [] for section in config.PROBED},
    )


def fleet(redis: Any, repo: str = REPO) -> None:
    redis.sadd(f"{store.PREFIX}:index", "crew")
    redis.hset(
        f"{store.PREFIX}:crew:config",
        mapping={
            "slug": "crew",
            "repo": "/elsewhere/fleet",
            "repo_origin": repo,
            "max_eng": "1",
            "max_ci": "1",
            "state": "running",
        },
    )


def publish_host(
    redis: Any,
    root: Path,
    hive_id: str,
    monkeypatch: pytest.MonkeyPatch,
    repos: list[str],
    files: dict[str, str],
    environ: dict[str, str] | None = None,
) -> dict[str, Any]:
    home = root / hive_id
    state = home / ".agentihooks"
    state.mkdir(parents=True)
    profile = home / "profile-source"
    profile.mkdir()
    (profile / "CLAUDE.md").write_text("parity fixture")
    (profile / "profile.yml").write_text("package_features: false\n")
    (state / "state.json").write_text(
        json.dumps(
            {
                "linked_profiles": [{"name": "parity", "path": str(profile)}],
                "targets": {"global": {"claude": {"profile": "parity"}}},
            }
        )
    )
    for name, content in files.items():
        target = home / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content)
    registry.update(redis, hive_id, [f"name={hive_id}"])
    registry.beat(redis, hive_id, {"heartbeat_at": int(time.time() * 1000)})
    with monkeypatch.context() as patch:
        patch.setattr(
            config.os,
            "environ",
            {
                "MUTANT_UNDER_TEST": config.os.environ.get("MUTANT_UNDER_TEST", ""),
                "HOME": str(home),
                "AGENTIHOOKS_HOME": str(state),
                **(environ or {}),
            },
        )
        patch.setattr(config.Path, "home", lambda: home)
        config.publish(redis, hive_id, repos)
    found = config.read(redis, hive_id)
    assert found is not None
    return found


def compare(redis: Any, monkeypatch: pytest.MonkeyPatch) -> int:
    monkeypatch.setattr(cli, "redis_client", lambda: redis)
    return cli.main(["compare", "--base", "root"])


@pytest.mark.feature("hive-compare-like-for-like")
def test_catalog_names_grade_only_present_process_settings(
    redis: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.hive.bundle_origin import SETTINGS_PATH

    bao = object()
    reader = Mock(return_value=({"SHARED_KEY": "fixture", "AGENTIHOOKS_HIVE_URL": "fixture"}, 1))
    monkeypatch.setattr(openbao_kv, "from_env", lambda environ: bao)
    monkeypatch.setattr(openbao_kv, "read", reader)
    base = publish_host(redis, tmp_path, "root", monkeypatch, [], {}, {"SHARED_KEY": "fixture", "TERM": "fixture"})
    member = publish_host(redis, tmp_path, "member", monkeypatch, [], {}, {"AGENTIHOOKS_HIVE_URL": "fixture"})
    reader.assert_called_with(bao, SETTINGS_PATH)
    assert base["settings"] == ["SHARED_KEY"]
    assert member["settings"] == []
    assert compare(redis, monkeypatch) == 1
    assert "  settings missing SHARED_KEY\n" in capsys.readouterr().out


@pytest.mark.feature("hive-compare-like-for-like")
def test_missing_catalog_never_publishes_an_equal_snapshot(
    redis: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(openbao_kv, "from_env", lambda environ: object())
    monkeypatch.setattr(openbao_kv, "read", lambda bao, path: ({}, 0))
    with pytest.raises(registry.HiveError, match="^the shared settings catalog is missing$"):
        publish_host(redis, tmp_path, "root", monkeypatch, [], {})
    assert config.read(redis, "root") is None


@pytest.mark.feature("hive-compare-like-for-like")
@pytest.mark.parametrize(
    "local",
    [
        "AGENTIHOOKS_HIVE_ID",
        "AGENTIHOOKS_HIVE_URL",
        "AGENTIHOOKS_HIVE_LEDGER_CREDENTIAL",
        "AGENTIHOOKS_BUS_SCOPED",
        "SWARM_SECRET",
        "AGENTIHOOKS_LEDGER_AGENT_TOKEN",
        "HIVE_NAME",
        "HIVE_READY_FILE",
        "AGENTIHOOKS_HIVE_REDIS_URL",
        "AGENTIHOOKS_BUS_CREDENTIALS",
        "AGENTIHOOKS_BUS_BIND",
        "AGENTIHOOKS_BUS",
        "AGENTIHOOKS_BUS_URL",
        "AGENTIHOOKS_BUS_SWARMS",
        "AGENTIHOOKS_SWARM_URL",
        "AGENTIHOOKS_DEPLOYMENT",
    ],
)
def test_each_declared_local_key_is_excluded_without_hiding_its_shared_neighbor(
    redis: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, local: str
) -> None:
    found = publish_host(
        redis,
        tmp_path,
        "root",
        monkeypatch,
        [],
        {".agentihooks/hive.env": f"{local}=fixture\n{local}_SHARED=fixture\n"},
    )
    assert found["settings"] == [f"{local}_SHARED"]


@pytest.mark.feature("hive-compare-like-for-like")
def test_full_join_environment_does_not_create_shared_setting_gaps(
    redis: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    saved = join.save(
        tmp_path / "join",
        "http://hive.example.test",
        {
            "id": "member",
            "ledger_credential": "fixture",
            "redis_url": "redis://redis.example.test/0",
            "nats_credentials": "fixture",
            "bus_url": "nats://bus.example.test",
            "bus_scoped": True,
            "bus_swarms": ["crew"],
        },
        {
            "AGENTIHOOKS_BUS": "nats",
            "AGENTIHOOKS_BUS_URL": "nats://bus.example.test",
            "AGENTIHOOKS_SWARM_URL": "http://swarm.example.test",
            "AGENTIHOOKS_DEPLOYMENT": "distributed",
        },
    )
    publish_host(redis, tmp_path, "root", monkeypatch, [], {".env": "BRAIN_URL=fixture\n"})
    member = publish_host(
        redis,
        tmp_path,
        "member",
        monkeypatch,
        [],
        {".env": "BRAIN_URL=fixture\n", ".agentihooks/hive.env": saved.read_text()},
    )
    assert member["settings"] == ["BRAIN_URL"]
    assert compare(redis, monkeypatch) == 0
    assert "member\tequal\t" in capsys.readouterr().out


@pytest.mark.feature("hive-compare-like-for-like")
def test_personal_clone_does_not_change_compare_output_or_exit(
    redis: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fleet(redis)
    base = publish_host(redis, tmp_path, "root", monkeypatch, [REPO, PERSONAL], {})
    publish_host(redis, tmp_path, "member", monkeypatch, [REPO], {})
    assert compare(redis, monkeypatch) == 0
    output = capsys.readouterr().out
    assert "member\tequal\t" in output
    assert PERSONAL not in output
    assert base["repos"] == [REPO]


@pytest.mark.feature("hive-compare-like-for-like")
def test_declared_per_hive_keys_do_not_change_compare_output_or_exit(
    redis: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fleet(redis)
    base = publish_host(redis, tmp_path, "root", monkeypatch, [REPO], {".agentihooks/.env": "BRAIN_URL=fixture\n"})
    member = publish_host(
        redis,
        tmp_path,
        "member",
        monkeypatch,
        [REPO],
        {
            ".agentihooks/.env": "BRAIN_URL=fixture\nHIVE_NAME=member\nHIVE_READY_FILE=fixture\nAGENTIHOOKS_HIVE_URL=fixture\n"
        },
    )
    assert compare(redis, monkeypatch) == 0
    assert "member\tequal\t" in capsys.readouterr().out
    assert member["settings"] == base["settings"] == ["BRAIN_URL"]


@pytest.mark.feature("hive-compare-like-for-like")
def test_home_and_state_sources_grade_the_same_shared_keys(
    redis: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fleet(redis)
    base = publish_host(
        redis, tmp_path, "root", monkeypatch, [REPO], {".env": "BRAIN_URL=fixture\nSHARED_CUSTOM_KEY=fixture\n"}
    )
    member = publish_host(
        redis,
        tmp_path,
        "member",
        monkeypatch,
        [REPO],
        {".agentihooks/.env": "BRAIN_URL=fixture\n", ".agentihooks/operator.env": "SHARED_CUSTOM_KEY=fixture\n"},
    )
    assert compare(redis, monkeypatch) == 0
    assert "member\tequal\t" in capsys.readouterr().out
    assert member["settings"] == base["settings"] == ["BRAIN_URL", "SHARED_CUSTOM_KEY"]
    assert "fixture" not in json.dumps(member)
    assert str(tmp_path) not in json.dumps(member)


@pytest.mark.feature("hive-compare-like-for-like")
@pytest.mark.parametrize("shared", ["BRAIN_URL", "HIVE_SHARED_POLICY", "AGENTIHOOKS_HIVE_SHARED_POLICY"])
def test_missing_shared_key_stays_named_and_returns_one(
    redis: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], shared: str
) -> None:
    fleet(redis)
    publish_host(redis, tmp_path, "root", monkeypatch, [REPO], {".env": f"{shared}=fixture\n"})
    publish_host(redis, tmp_path, "member", monkeypatch, [REPO], {})
    assert compare(redis, monkeypatch) == 1
    assert f"  settings missing {shared}\n" in capsys.readouterr().out


@pytest.mark.feature("hive-compare-like-for-like")
def test_missing_swarm_repository_stays_named_and_returns_one(
    redis: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fleet(redis)
    publish_host(redis, tmp_path, "root", monkeypatch, [REPO, PERSONAL], {})
    publish_host(redis, tmp_path, "member", monkeypatch, [], {})
    assert compare(redis, monkeypatch) == 1
    output = capsys.readouterr().out
    assert f"  repos missing {REPO}\n" in output
    assert PERSONAL not in output


@pytest.mark.feature("hive-compare-like-for-like")
def test_placement_named_repo_is_graded_without_a_swarm_config(
    redis: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    registry.register(redis, "member", "member", [REPO])
    base = publish_host(redis, tmp_path, "root", monkeypatch, [REPO, PERSONAL], {})
    publish_host(redis, tmp_path, "member", monkeypatch, [], {})
    assert compare(redis, monkeypatch) == 1
    assert f"  repos missing {REPO}\n" in capsys.readouterr().out
    assert base["repos"] == [REPO]


@pytest.mark.feature("hive-compare-like-for-like")
def test_no_swarm_or_placement_means_no_required_clones(
    redis: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    publish_host(redis, tmp_path, "root", monkeypatch, [PERSONAL], {})
    publish_host(redis, tmp_path, "member", monkeypatch, [], {})
    assert compare(redis, monkeypatch) == 0
    assert PERSONAL not in capsys.readouterr().out


@pytest.mark.feature("hive-compare-like-for-like")
def test_runtime_service_names_do_not_become_shared_settings(
    redis: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    found = publish_host(
        redis,
        tmp_path,
        "root",
        monkeypatch,
        [],
        {".agentihooks/hive-container.env": "SWARM_HIVE_001_SERVICE_HOST=fixture\n"},
        {"SWARM_HIVE_001_SERVICE_HOST": "fixture", "TERM": "fixture"},
    )
    assert found["settings"] == []


@pytest.mark.feature("hive-compare-real-gaps")
def test_per_host_redis_urls_are_not_settings_gaps(
    redis: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    local = "REDIS_URL=fixture\nAGENTIHOOKS_SWARM_REDIS_URL=fixture\nBRAIN_URL=fixture\n"
    base = publish_host(redis, tmp_path, "root", monkeypatch, [], {".env": local})
    publish_host(redis, tmp_path, "member", monkeypatch, [], {".env": "BRAIN_URL=fixture\n"})
    assert base["settings"] == ["BRAIN_URL"]
    assert compare(redis, monkeypatch) == 0
    assert "member\tequal\t" in capsys.readouterr().out


@pytest.mark.feature("hive-compare-real-gaps")
def test_host_only_names_are_not_settings_gaps(
    redis: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.hive import setup

    named = "".join(f"{name}=fixture\n" for name in setup.HOST_ONLY)
    environ = {"HOST_PATH_KEY": "/fixture/path", "HOST_LOCAL_KEY": "http://localhost:4000"}
    base = publish_host(
        redis,
        tmp_path,
        "root",
        monkeypatch,
        [],
        {".env": f"{named}HOST_PATH_KEY=fixture\nHOST_LOCAL_KEY=fixture\nBRAIN_URL=fixture\n"},
        environ,
    )
    publish_host(redis, tmp_path, "member", monkeypatch, [], {".env": "BRAIN_URL=fixture\n"})
    assert base["settings"] == ["BRAIN_URL"]
    assert compare(redis, monkeypatch) == 0
    assert "member\tequal\t" in capsys.readouterr().out
    assert "/fixture/path" not in json.dumps(base)


@pytest.mark.feature("hive-compare-real-gaps")
def test_a_name_at_its_shipped_default_is_not_a_gap_and_a_changed_one_is(
    redis: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert config.SHIPPED_DEFAULTS.is_file()
    defaults = tmp_path / "env.defaults.json"
    defaults.write_text(json.dumps({"SHIPPED_KEY": "fixture-default", "CHANGED_KEY": "fixture-default"}))
    monkeypatch.setattr(config, "SHIPPED_DEFAULTS", defaults)
    environ = {"SHIPPED_KEY": "fixture-default", "CHANGED_KEY": "fixture-changed"}
    base = publish_host(
        redis, tmp_path, "root", monkeypatch, [], {".env": "SHIPPED_KEY=fixture\nCHANGED_KEY=fixture\n"}, environ
    )
    publish_host(redis, tmp_path, "member", monkeypatch, [], {})
    assert base["settings"] == ["CHANGED_KEY"]
    assert compare(redis, monkeypatch) == 1
    output = capsys.readouterr().out
    assert "  settings missing CHANGED_KEY\n" in output
    assert "SHIPPED_KEY" not in output
    assert "fixture-changed" not in json.dumps(base) + output
    assert "fixture-default" not in json.dumps(base) + output


@pytest.mark.feature("hive-compare-real-gaps")
def test_profile_settings_env_names_count_on_both_sides(
    redis: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    profile = json.dumps({"env": {"PROFILE_KEY": "fixture-profile"}})
    base = publish_host(
        redis, tmp_path, "root", monkeypatch, [], {".env": "PROFILE_KEY=fixture\n", ".claude/settings.json": profile}
    )
    member = publish_host(redis, tmp_path, "member", monkeypatch, [], {".claude/settings.json": profile})
    publish_host(redis, tmp_path, "plain", monkeypatch, [], {})
    assert base["settings"] == member["settings"] == ["PROFILE_KEY"]
    assert compare(redis, monkeypatch) == 1
    output = capsys.readouterr().out
    assert "member\tequal\t" in output
    assert "  settings missing PROFILE_KEY\n" in output
    assert "fixture-profile" not in json.dumps(member) + output


@pytest.mark.feature("hive-compare-delivered-settings")
def test_a_member_counts_base_settings_its_environment_delivers(
    redis: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    base = publish_host(
        redis, tmp_path, "root", monkeypatch, [], {".env": "DELIVERED_KEY=fixture\nEMPTY_KEY=fixture\n"}
    )
    member = publish_host(
        redis, tmp_path, "member", monkeypatch, [], {}, {"DELIVERED_KEY": "fixture-delivered", "EMPTY_KEY": ""}
    )
    assert base["settings"] == ["DELIVERED_KEY", "EMPTY_KEY"]
    assert member["settings"] == ["DELIVERED_KEY"]
    assert compare(redis, monkeypatch) == 1
    output = capsys.readouterr().out
    assert "  settings missing EMPTY_KEY\n" in output
    assert "DELIVERED_KEY" not in output
    assert "fixture-delivered" not in json.dumps(member) + output


@pytest.mark.feature("hive-compare-delivered-settings")
def test_an_environment_name_no_base_list_holds_is_never_published(
    redis: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    publish_host(redis, tmp_path, "root", monkeypatch, [], {".env": "DELIVERED_KEY=fixture\n"})
    environ = {"DELIVERED_KEY": "fixture", "UNLISTED_KEY": "fixture", "bad name=": "fixture"}
    member = publish_host(redis, tmp_path, "member", monkeypatch, [], {}, environ)
    assert member["settings"] == ["DELIVERED_KEY"]
    assert compare(redis, monkeypatch) == 0
    assert "member\tequal\t" in capsys.readouterr().out


@pytest.mark.feature("hive-compare-delivered-settings")
@pytest.mark.parametrize(
    "base", ["unpublished", "redis down", "not json", "not an object", "not a list", "not only names"]
)
def test_an_unreadable_base_list_publishes_todays_settings_without_raising(
    redis: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, base: str
) -> None:
    from redis.exceptions import ConnectionError as RedisConnectionError

    key = f"{registry.key('root')}:config"
    raw = {
        "redis down": json.dumps({"settings": ["DELIVERED_KEY"]}),
        "not json": "{",
        "not an object": '["DELIVERED_KEY"]',
        "not a list": json.dumps({"settings": {"DELIVERED_KEY": 1}}),
        "not only names": json.dumps({"settings": ["DELIVERED_KEY", 1]}),
    }
    if base in raw:
        redis.set(key, raw[base])
    if base == "redis down":
        reader = redis.get

        def get(name: str) -> Any:
            if name == key:
                raise RedisConnectionError("fixture")
            return reader(name)

        monkeypatch.setattr(redis, "get", get)
    environ = {"DELIVERED_KEY": "fixture"}
    member = publish_host(redis, tmp_path, "member", monkeypatch, [], {".env": "OWN_KEY=fixture\n"}, environ)
    assert member["settings"] == ["OWN_KEY"]


@pytest.mark.feature("hive-compare-delivered-settings")
def test_the_base_hive_publish_ignores_its_own_earlier_list(
    redis: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    redis.set(f"{registry.key('root')}:config", json.dumps({"settings": ["EARLIER_KEY"]}))
    base = publish_host(
        redis, tmp_path, "root", monkeypatch, [], {".env": "OWN_KEY=fixture\n"}, {"EARLIER_KEY": "fixture"}
    )
    assert base["settings"] == ["OWN_KEY"]


@pytest.mark.feature("hive-compare-delivered-settings")
def test_part_one_exclusions_still_apply_to_names_the_base_list_adds(
    redis: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    defaults = tmp_path / "env.defaults.json"
    defaults.write_text(json.dumps({"SHIPPED_KEY": "fixture-default"}))
    monkeypatch.setattr(config, "SHIPPED_DEFAULTS", defaults)
    listed = ["REDIS_URL", "AGENTIHOOKS_HIVE_URL", "ANTON_HOST", "HOST_LOCAL_KEY", "SHIPPED_KEY", "PROFILE_KEY", "KEPT"]
    redis.set(f"{registry.key('root')}:config", json.dumps({"settings": listed}))
    environ = {name: "fixture" for name in listed} | {
        "HOST_LOCAL_KEY": "http://localhost:4000",
        "SHIPPED_KEY": "fixture-default",
        "PROFILE_KEY": "",
    }
    profile = json.dumps({"env": {"PROFILE_KEY": "fixture-profile"}})
    member = publish_host(redis, tmp_path, "member", monkeypatch, [], {".claude/settings.json": profile}, environ)
    assert member["settings"] == ["KEPT", "PROFILE_KEY"]
