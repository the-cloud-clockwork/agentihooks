import os
import shutil
from pathlib import Path

import pytest

from tests.chart_controller_rollout import container, controller_docs, render

CHART = Path(__file__).resolve().parents[1] / "deploy" / "helm" / "agentihooks-swarm"
RELOAD = "secret.reloader.stakater.com/reload"


@pytest.mark.feature("swarm-record-grants")
@pytest.mark.parametrize("sources", ["none", "controller", "shared"])
def test_the_controller_reloads_every_consumed_secret_once(
    sources: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    helm = shutil.which("helm")
    assert helm is not None
    shutil.copy2(helm, tmp_path / "helm")
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    settings: dict[str, str] = {}
    required: set[str] = set()
    if sources != "none":
        settings.update(
            {
                "controller.secretEnv[0].name": "AGENTIHOOKS_BUS_CREDENTIALS",
                "controller.secretEnv[0].secretName": "agentihooks-swarm-hub",
                "controller.secretEnv[0].key": "credentials",
                "controller.secretEnv[1].name": "AGENTIHOOKS_BUS_USER",
                "controller.secretEnv[1].secretName": "agentihooks-swarm-hub",
                "controller.secretEnv[1].key": "user",
            }
        )
        required.add("agentihooks-swarm-hub")
    if sources == "shared":
        settings.update(
            {
                "secretEnv[0].name": "AGENTIHOOKS_SHARED_TOKEN",
                "secretEnv[0].secretName": "swarm-shared",
                "secretEnv[0].key": "token",
                "envFromSecrets[0]": "swarm-env",
                "envFromSecrets[1]": "agentihooks-swarm-hub",
            }
        )
        required.update(("swarm-shared", "swarm-env"))
    flags = [part for key, value in settings.items() for part in ("--set", f"{key}={value}")]

    rendered = render(str(CHART), *flags)

    assert rendered.returncode == 0, rendered.stderr
    docs = controller_docs(rendered.stdout)
    current = container(docs)
    consumed = {
        row["valueFrom"]["secretKeyRef"]["name"]
        for row in current.get("env", [])
        if "secretKeyRef" in row.get("valueFrom", {})
    }
    consumed.update(row["secretRef"]["name"] for row in current.get("envFrom", []) if "secretRef" in row)
    assert required <= consumed
    annotations = docs["Deployment"]["metadata"].get("annotations", {})
    assert (RELOAD in annotations) is bool(consumed)
    actual = annotations[RELOAD].split(",") if consumed else []
    assert sorted(actual) == sorted(consumed)
