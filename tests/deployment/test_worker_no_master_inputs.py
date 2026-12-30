import subprocess
import sys
from pathlib import Path

import pytest

from tests.deployment import test_worker_hive as worker

pytestmark = pytest.mark.unit

URL = "https://bao.example.test"
TOKEN = "fixture-bao-token"
LOGIN = "fixture-master-login"
VAULT = f"OPENBAO_URL={URL}\nOPENBAO_TOKEN={TOKEN}\n"
WATCH = f"""#!{sys.executable}
import os, sys
from pathlib import Path

home, called = Path(os.environ["AGENTIHOOKS_HOME"]), " ".join([Path(sys.argv[0]).name, *sys.argv[1:]])
lines = []
for whose, pid in (("own", os.getpid()), ("starter", os.getppid())):
    held = Path("/proc", str(pid), "environ").read_bytes().split(b"\\0")
    lines += [f"{{called}}: {{whose}} {{name}}" for name in ("OPENBAO_URL", "OPENBAO_TOKEN")
              if any(entry.startswith(name.encode() + b"=") for entry in held)]
lines += [f"{{called}}: file {{path.name}}" for path in home.glob("*.env") if "OPENBAO_" in path.read_text()]
lines += [f"{{called}}: login {{path.name}}" for path in home.glob("master-login*")]
with (home / "seen").open("a") as stream:
    stream.writelines(line + "\\n" for line in lines)
os.execv(sys.argv[0] + "-stub", sys.argv)
"""


def _start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, saved: str, mounted: str, cluster: bool, declared: str
) -> tuple[subprocess.CompletedProcess[str], str, Path]:
    run = worker.run_startup

    def on_a_kept_home(env: dict[str, str]) -> subprocess.CompletedProcess[str]:
        home, tools = Path(env["AGENTIHOOKS_HOME"]), Path(env["PATH"].partition(":")[0])
        for name in ("master-login", "master-login-2"):
            (home / name / "claude").mkdir(parents=True)
            (home / name / "claude" / ".credentials.json").write_text(LOGIN)
        (home / "master-services").mkdir()
        (home / "master-services" / "access.env").write_text(VAULT)
        (home / "hive-container.env").write_text("HIVE_MASTER_SERVICES='openbao claude-login'\n")
        for tool in ("agentihooks", "sshd"):
            (tools / tool).rename(tools / f"{tool}-stub")
            (tools / tool).write_text(WATCH)
            (tools / tool).chmod(0o755)
        env.pop("KUBERNETES_SERVICE_HOST", None)
        place = {"KUBERNETES_SERVICE_HOST": "10.43.0.1"} if cluster else {}
        return run({**env, **place, "OPENBAO_URL": URL, "OPENBAO_TOKEN": TOKEN, "HIVE_MASTER_SERVICES": declared})

    monkeypatch.setitem(worker.SAVED, "kept", saved)
    monkeypatch.setattr(worker, "JOINED", mounted)
    monkeypatch.setattr(worker, "run_startup", on_a_kept_home)
    result, commands, home, _ = worker.startup(tmp_path, credential="kept", ssh=True)
    return result, commands, home


def _holding(*roots: Path) -> list[str]:
    files = [path for root in roots for path in root.rglob("*") if path.is_file()]
    values = [value.encode() for value in (TOKEN, URL, LOGIN)]
    return sorted(path.name for path in files if any(value in path.read_bytes() for value in values))


@pytest.mark.parametrize(
    ("saved", "mounted", "declared"),
    [
        (worker.REFRESHED + VAULT, worker.JOINED, ""),
        (worker.REFRESHED + VAULT, worker.JOINED + VAULT, " "),
        (worker.OTHER + VAULT, worker.JOINED + VAULT, ""),
    ],
    ids=["kept credential", "blank declaration", "newly mounted credential"],
)
@pytest.mark.feature("hive-no-master-inputs")
def test_a_pod_without_master_services_starts_nothing_that_sees_the_inputs_a_kept_home_held(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, saved: str, mounted: str, declared: str
) -> None:
    result, commands, home = _start(
        tmp_path, monkeypatch, saved=saved, mounted=mounted, cluster=True, declared=declared
    )
    assert result.returncode == 0, result.stderr
    assert (home / "seen").read_text() == ""
    assert _holding(home, tmp_path / "home") == []
    assert not list(home.glob("master-login*"))
    assert "AGENTIHOOKS_HIVE_LEDGER_CREDENTIAL=fixture-ledger" in (home / "hive.env").read_text()
    assert TOKEN not in result.stdout + result.stderr
    assert commands.endswith("hive run\n")


@pytest.mark.parametrize(("cluster", "declared"), [(False, ""), (True, "gws")])
@pytest.mark.feature("hive-no-master-inputs")
def test_a_start_outside_a_cluster_or_with_master_services_keeps_the_vault_settings_and_the_logins(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cluster: bool, declared: str
) -> None:
    saved = worker.REFRESHED + VAULT
    result, commands, home = _start(
        tmp_path, monkeypatch, saved=saved, mounted=worker.JOINED, cluster=cluster, declared=declared
    )
    assert result.returncode == 0, result.stderr
    seen = (home / "seen").read_text().splitlines()
    assert "agentihooks hive run: own OPENBAO_TOKEN" in seen
    assert _holding(home).count(".credentials.json") == 2
    assert "hive.env" in _holding(home)
    assert commands.endswith("hive run\n")
