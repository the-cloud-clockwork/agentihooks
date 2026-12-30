import json
import stat
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import patch

import pytest

from scripts import install
from scripts.hive import bundle_origin, setup
from tests.codex_fakes import BAO_TOKEN, BAO_URL, FakeBao

ROOT = Path(__file__).parents[1]
RETIRED = "AGENTIHOOKS_MASTER_CLAUDE_LOGIN"
RECORD = f"/v1/secret/data/{bundle_origin.SETTINGS_PATH}"
pytestmark = pytest.mark.unit


@pytest.fixture
def env_file(tmp_path: Path) -> Iterator[Path]:
    path = tmp_path / ".env"
    with patch.object(install, "_ENV_FILE_DST", path), patch.object(install, "AGENTIHOOKS_STATE_DIR", tmp_path):
        yield path


def overrides(path: Path) -> str:
    return path.read_text().split("# User overrides\n", 1)[1]


@pytest.mark.parametrize(
    "statement",
    [
        f"{RETIRED}=fixture-value\n",
        f"export {RETIRED}='fixture-value'\n",
        f'  {RETIRED} = "fixture-value\nsecond-line" # note\n',
    ],
)
@pytest.mark.feature("retired-settings-leave")
def test_an_install_drops_a_retired_setting_and_keeps_every_other_line(
    env_file: Path, capsys: pytest.CaptureFixture[str], statement: str
) -> None:
    before = f"# mine\nCUSTOM=kept-value\n{RETIRED}_ORDER=near\n\n"
    after = f"# {RETIRED}=a comment\nNOTE='first\n{RETIRED}=quoted\n'\nnot a setting\nLAST=1\n"
    env_file.write_text(before + statement + after)
    install._seed_user_env_file()
    assert overrides(env_file) == before + after
    assert stat.S_IMODE(env_file.stat().st_mode) == 0o600
    printed = capsys.readouterr().out
    assert RETIRED in printed
    assert "fixture-value" not in printed
    assert "kept-value" not in printed


@pytest.mark.feature("retired-settings-leave")
def test_a_second_install_changes_nothing_and_names_no_retired_setting(
    env_file: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    env_file.write_text(f"CUSTOM=1\n{RETIRED}=true\n")
    install._seed_user_env_file()
    first = env_file.read_bytes()
    assert RETIRED.encode() not in first
    capsys.readouterr()
    assert install._seed_user_env_file() == []
    assert env_file.read_bytes() == first
    assert RETIRED not in capsys.readouterr().out


@pytest.mark.feature("retired-settings-leave")
def test_a_write_that_fails_midway_leaves_the_env_file_whole(env_file: Path) -> None:
    text = f"CUSTOM=1\n{RETIRED}=true\n"
    env_file.write_text(text)
    with patch("os.replace", side_effect=OSError("disk full")), pytest.raises(OSError, match="disk full"):
        install._seed_user_env_file()
    assert env_file.read_text() == text
    assert list(env_file.parent.glob(".env*")) == [env_file]


def workstation(home: Path, name: str = RETIRED) -> dict[str, str]:
    (home / ".env").write_text(f"{name}=file-value\nLITELLM_URL=file-value\n")
    return {
        "HOME": str(home),
        "AGENTIHOOKS_HOME": str(home),
        "OPENBAO_URL": BAO_URL,
        "OPENBAO_TOKEN": BAO_TOKEN,
        "LITELLM_URL": "https://models.example.test",
        name: "fixture-value",
    }


@pytest.mark.parametrize("name", [RETIRED, "BRAIN_REFRESH_TOOL_CALLS"])
@pytest.mark.feature("retired-settings-leave")
def test_hive_setup_takes_a_retired_setting_out_of_the_shared_record(tmp_path: Path, name: str) -> None:
    fake = FakeBao({name: "fixture-value", "KEPT_BY_HAND": "fixture-kept"}, version=2, path=RECORD)
    report = setup.publish(workstation(tmp_path, name), bundle_origin.SETTINGS_PATH, False, fake)
    assert name not in fake.data
    assert fake.data["KEPT_BY_HAND"] == "fixture-kept"
    assert fake.data["LITELLM_URL"] == "https://models.example.test"
    assert f"{name} (retired)" in report
    assert "fixture-value" not in report


@pytest.mark.feature("retired-settings-leave")
def test_a_dry_run_names_the_retired_setting_as_left_out(tmp_path: Path) -> None:
    report = setup.publish(workstation(tmp_path), bundle_origin.SETTINGS_PATH, True)
    written, left_out = report.split("; left out ", 1)
    assert RETIRED not in written
    assert f"{RETIRED} (retired)" in left_out


@pytest.mark.feature("retired-settings-leave")
def test_no_code_reads_a_listed_name_and_the_compare_accepts_none() -> None:
    from scripts.hive import config

    listed = json.loads((ROOT / "profiles" / "_base" / "env.retired.json").read_text())
    assert listed[RETIRED]
    assert not listed.keys() & (setup.HOST_ONLY.keys() | config.HIVE_ONLY.keys() | config.PER_HIVE_SETTINGS)
    assert not listed.keys() & install._discover_user_env_defaults().keys()
    sources = [path.read_text() for folder in ("scripts", "hooks") for path in (ROOT / folder).rglob("*.py")]
    assert [name for name in listed if any(f'"{name}"' in text for text in sources)] == []
